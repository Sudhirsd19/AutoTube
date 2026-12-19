"""Script Quality & Audience Engagement Verification Gate (Pre-TTS / Pre-Render).

Runs two complementary verification layers before any TTS synthesis or video render starts:
1. Deterministic Local Rules (0ms, zero API cost):
   - Named entity & factual clarity (rejects nameless riddles like "यह अनोखा जीव")
   - Double outro / premature Scene N-1 CTA detection & cleanup
   - Weak opening cliché blocker ("Did you know", "नमस्ते दोस्तों", etc.)
   - 0.90x voice-speed word-budget & YouTube Shorts <60s safety check
   - Scene pacing & adjacent visual_subject diversity
   - Language purity (Hindi Devanagari vs English Noir) & pinned comment strength
2. Lightweight AI Engagement Critic (0-100 score across Hook, Clarity/Depth, Retention, Ending)
   with 1 targeted auto-heal rewrite when critical issues are detected.
"""

import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from autotube.scripting.models import ShortScene, ShortScript
from autotube.utils.console import print_info, print_success, print_warning


# Weak clichés that hurt 2-second scroll-stop retention
_WEAK_OPENERS_EN = (
    "did you know",
    "have you ever wondered",
    "welcome back",
    "hello everyone",
    "hello friends",
    "hey guys",
    "in this video",
    "today we will",
    "today i am going to",
    "here are 3",
    "here are three",
)

_WEAK_OPENERS_HI = (
    "नमस्ते दोस्तों",
    "हेलो दोस्तों",
    "स्वागत है आपका",
    "आज हम बात करेंगे",
    "आज के इस वीडियो में",
    "क्या आप जानते हैं कि",
    "क्या आपने कभी सोचा है",
    "एक बार की बात है",
)

# Anonymous placeholder phrasing when a script hides the real entity
_VAGUE_ENTITY_PATTERNS = (
    "यह अनोखा जीव",
    "एक ऐसा अनोखा जीव",
    "एक अनोखा जीव",
    "इस रहस्यमयी जीव",
    "इस अनोखे जीव",
    "इस अद्भुत जीव",
    "इस अनोखी प्रजाति",
    "यह रहस्यमयी प्राणी",
    "इस जीव की",
    "इस जीव को",
    "यह जीव",
    "वह कौन सा जीव",
    "वह कौन सा रहस्यमयी",
    "mysterious unnamed creature",
    "this strange creature",
    "this mysterious animal",
)

# Known concrete entities/proper indicators (non-exhaustive; supplemented by topic nouns & numbers)
_NAMED_ENTITIES_HINT = (
    "चीता", "चीते", "बाज़", "बाज", "झींगा", "ऑक्टोपस", "जेलीफ़िश", "जेलीफिश",
    "शार्क", "हनी बैजर", "एक्सोलोटल", "टार्डिग्रेड", "बीटल", "ईल", "लायरबर्ड",
    "कोबरा", "मगरमच्छ", "व्हेल", "डॉल्फ़िन", "शेर", "बाघ", "तेंदुआ", "सांप",
    "बिच्छू", "मेढक", "मेंढक", "कछुआ", "ब्लैक होल", "न्यूट्रॉन", "मैग्नेटर",
    "नेबुला", "कैलाश", "अजंता", "एलोरा", "बरमूडा", "मारियाना", "पॉइंट नीमो",
    "गीता", "कृष्ण", "अर्जुन", "चाणक्य", "डबल स्लिट", "टाइम डाइलेशन", "क्वांटम",
    "टॉरेड", "रोसवेल", "पैन अमेरिकन", "फ्लाईट", "वॉयजर", "लौह स्तंभ", "तंजावुर",
    "cheetah", "falcon", "shrimp", "octopus", "jellyfish", "shark", "badger",
    "axolotl", "tardigrade", "beetle", "eel", "whale", "dolphin", "cobra",
    "amazon", "anaconda", "bermuda", "black hole", "neutron star", "kailasa",
    "roswell", "pyramids", "mariana", "krishna", "arjuna", "quantum",
)

_HOOK_ENGAGEMENT_MARKERS_EN = (
    "you", "your", "stop", "notice", "never", "nobody", "truth", "secret",
    "silent", "silence", "dark", "cold", "second", "impossible", "banned",
    "hidden", "lost", "break", "dead", "survive", "kill", "mistake",
)

_HOOK_ENGAGEMENT_MARKERS_HI = (
    "अगर आपको", "रुकिए", "ध्यान से", "सच", "खौफनाक", "चौंकाने", "असंभव",
    "कभी", "सेकंड", "साल", "करोड़", "लाख", "किमी", "डिग्री", "वोल्ट",
    "तुम", "आप", "99%", "1%", "मौत", "ज़हर", "जहर", "असली", "गुप्त",
)

_DARK_EMOTION_WORDS = (
    "you", "your", "they", "them", "silence", "silent", "quiet", "loyalty",
    "loyal", "pain", "alone", "lonely", "cold", "break", "breaking", "peace",
    "respect", "used", "useful", "trust", "betray", "boundary", "boundaries",
    "fake", "sleep", "notice", "stop", "outgrow", "regret", "truth",
)

_TWIST_FACT_MARKERS = (
    "लेकिन", "परंतु", "असली सच", "चौंकाने", "जबकि", "दरअसल", "सबसे बड़ा",
    "वैज्ञानिक", "असंभव", "लेकिन असली", "परिवार", "लेकिन सच", "बदल",
    "but ", "however", "until ", "here is", "that's when", "darkest truth",
    "hardest truth", "once you", "turns out", "truth is", "realize",
    "%", "km/h", "किमी", "मीटर", "साल", "वोल्ट", "डिग्री", "टन", "seconds",
)

_PINNED_COMMENT_TRIGGERS = (
    "type ", "drop ", "comment", "agree or disagree", "be honest",
    "कमेंट", "लिखें", "बताएं", "हाँ", "ना", "type 1", "type 2", "?",
)


def _split_sentences(text: str) -> List[str]:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return []
    return [p.strip() for p in re.split(r"(?<=[।.!?])\s+", clean) if p.strip()]


def _has_named_entity(text: str, topic: str = "") -> bool:
    """Return True if opening text contains a concrete named entity, proper term, or topic noun (not vague placeholders)."""
    low = (text or "").lower()
    if any(ent in low for ent in _NAMED_ENTITIES_HINT):
        return True
    # Check meaningful non-riddle content words from topic (>=4 chars) that are NOT generic words
    generic_hi_en = {
        "जीव", "जानवर", "प्राणी", "प्रजाति", "रहस्य", "रहस्यमयी", "अनोखा", "अनोखे", "अनोखी",
        "अद्भुत", "शिकारी", "दुनिया", "सबसे", "खतरनाक", "चौंकाने", "वाला", "कौन", "क्या",
        "कैसे", "क्यों", "रीढ़", "हड्डी", "शारीरिक", "मोड़कर", "चकमा", "ताकत", "सुपरपावर",
        "चमत्कार", "प्रकृति", "रफ़्तार", "रफ्तार", "गति", "बनावट", "जीवन",
        "creature", "animal", "mystery", "secret", "amazing", "truth", "hidden", "which",
        "what", "spine", "muscle", "speed", "bends", "nature",
    }
    has_vague_placeholder = any(v in low for v in _VAGUE_ENTITY_PATTERNS)
    topic_tokens = [
        tok.lower()
        for tok in re.findall(r"[\w\u0900-\u097f]{4,}", topic or "")
        if tok.lower() not in generic_hi_en
    ]
    if topic_tokens and not has_vague_placeholder:
        if any(tok in low for tok in topic_tokens):
            return True
    # Quantitative concrete metrics (>=2 digits, e.g., 390 km/h, 1935, 80 tons)
    if re.search(r"\b(?:1[0-9]{2,}|[2-9][0-9]|19\d\d|20\d\d)\b", low):
        return True
    return False


class ScriptQualityGate:
    """Evaluates and self-heals generated Shorts scripts before TTS and video rendering."""

    MIN_PASS_SCORE = 78

    def evaluate(
        self,
        narration: str,
        *,
        scenes: Optional[List[Dict[str, Any]]] = None,
        topic: str = "",
        title: str = "",
        language: str = "en",
        is_short: bool = True,
        is_dark_mindset: bool = False,
        target_duration: int = 55,
        pinned_comment: str = "",
        niche: str = "",
        use_ai: bool = False,
        client: Any = None,
    ) -> Dict[str, Any]:
        """Score a script 0-100 across Hook, Clarity/Depth, Retention, and Ending, returning issues & verdict."""
        from autotube.scripting.generator import _is_outro_cta_sentence

        lang_low = (language or "en").lower()
        is_hi = lang_low in ("hi", "hindi")
        clean_narr = re.sub(r"\s+", " ", (narration or "").strip())
        words = clean_narr.split()
        word_count = len(words)
        sents = _split_sentences(clean_narr)

        issues: List[str] = []
        warnings: List[str] = []
        critical_blocks: List[str] = []

        # --- 1. HOOK SCORE (0..25) ---
        hook_score = 22
        first_sent = (scenes[0].get("narration") if scenes else (sents[0] if sents else clean_narr[:140])) or ""
        first_low = first_sent.lower().strip()
        first_15 = " ".join(first_low.split()[:15])
        weak_list = _WEAK_OPENERS_HI if is_hi else _WEAK_OPENERS_EN

        if not clean_narr or word_count < 12:
            hook_score = 0
            issues.append("Script is empty or critically too short.")
            critical_blocks.append("empty_script")
        else:
            if any(w in first_15 for w in weak_list):
                hook_score -= 14
                issues.append(f"Weak cliché opening detected in Scene 1: '{first_sent[:70]}'")
                critical_blocks.append("weak_opening_cliche")

            markers = _HOOK_ENGAGEMENT_MARKERS_HI if is_hi else _HOOK_ENGAGEMENT_MARKERS_EN
            has_hook_punch = ("?" in first_sent) or ("!" in first_sent) or any(m in first_low for m in markers)
            if has_hook_punch:
                hook_score = min(25, hook_score + 3)
            else:
                hook_score -= 6
                warnings.append("Opening line lacks an immediate question, paradox, number, or 2nd-person hook.")

            if len(first_sent.split()) > 26:
                hook_score -= 3
                warnings.append("Opening sentence is too long (>26 words) for a fast 2-second hook.")

        # --- 2. CLARITY & EMOTIONAL/FACT DEPTH SCORE (0..25) ---
        clarity_score = 22
        opening_window = " ".join(sents[:2]) if len(sents) >= 2 else clean_narr
        combined_niche_topic = f"{topic} {niche}".lower()
        needs_named_entity = (
            not is_dark_mindset
            and (
                any(k in combined_niche_topic for k in ("animal", "जानवर", "जीव", "पक्षी", "space", "अंतरिक्ष", "history", "ancient", "प्राचीन", "ocean", "समुद्र", "science", "विज्ञान"))
                or any(v in clean_narr.lower() for v in _VAGUE_ENTITY_PATTERNS)
            )
        )

        if is_dark_mindset:
            emotion_hits = sum(1 for kw in _DARK_EMOTION_WORDS if re.search(rf"\b{re.escape(kw)}\b", clean_narr.lower()))
            if emotion_hits >= 5:
                clarity_score = 25
            elif emotion_hits >= 3:
                clarity_score = 21
            else:
                clarity_score = 13
                issues.append("English Noir script feels generic/impersonal and lacks second-person emotional depth.")
                critical_blocks.append("weak_emotional_depth")
            if any(p in clean_narr.lower() for p in ("researchers found", "studies show", "scientists discovered", "welcome back")):
                clarity_score -= 6
                warnings.append("Dark Mindset monologue sounds like a textbook explainer instead of raw personal truth.")
        elif needs_named_entity:
            vague_hits = sum(1 for vp in _VAGUE_ENTITY_PATTERNS if vp in clean_narr.lower())
            has_entity = _has_named_entity(opening_window, topic=topic)
            if vague_hits >= 1 and not has_entity:
                clarity_score = 6
                issues.append(
                    "Named Entity Missing: Script refers to anonymous placeholder ('यह अनोखा जीव' / vague creature) without naming the real animal/subject in Scenes 1-2."
                )
                critical_blocks.append("missing_named_entity")
            elif not has_entity:
                clarity_score -= 7
                warnings.append("Topic subject/entity or concrete fact is not explicitly named early in Scenes 1-2.")
            else:
                clarity_score = 24

        # Language purity check
        if is_hi and clean_narr:
            if re.search(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\u0980-\u09FF]", clean_narr):
                clarity_score -= 10
                issues.append("Non-Devanagari foreign characters detected in Hindi narration.")
                critical_blocks.append("hindi_language_impurity")
            ascii_words = re.findall(r"\b[a-zA-Z]{3,}\b", clean_narr)
            if len(ascii_words) >= 4:
                clarity_score -= 8
                issues.append(f"Too many English words in pure Hindi narration: {ascii_words[:5]}")
                critical_blocks.append("hindi_language_impurity")
        elif (not is_hi) and lang_low.startswith("en") and clean_narr:
            if any("\u0900" <= ch <= "\u097f" for ch in clean_narr):
                clarity_score -= 12
                issues.append("Devanagari characters leaked into English script.")
                critical_blocks.append("hindi_leak_in_english")

        # --- 3. RETENTION, PACING & 0.90x SPEED BUDGET SCORE (0..25) ---
        retention_score = 22
        if is_short:
            if is_dark_mindset:
                min_w, max_w, hard_max_w = 50, 84, 96
            elif target_duration < 35:
                min_w, max_w, hard_max_w = 55, 88, 100
            else:
                min_w, max_w, hard_max_w = 82, 132, 140

            if word_count > hard_max_w:
                retention_score -= 12
                est_090 = round(word_count / 2.28, 1)
                issues.append(
                    f"Word count ({word_count} words ≈ {est_090}s at 0.90x voice speed) risks exceeding the 60s YouTube Shorts cutoff (target ≤ {max_w})."
                )
                critical_blocks.append("exceeds_shorts_60s_budget")
            elif word_count > max_w:
                retention_score -= 4
                warnings.append(f"Slightly long ({word_count} words); trim to ≤{max_w} words for crisp 0.90x pacing.")
            elif word_count < min_w:
                retention_score -= 10
                issues.append(f"Script too short ({word_count} words < {min_w} min); pacing may feel abrupt.")
                if word_count < 35:
                    critical_blocks.append("too_short_underfilled")

        # Mid-script twist / tension marker check
        mid_window = " ".join(sents[1:-1]) if len(sents) >= 3 else clean_narr
        if any(m in mid_window.lower() for m in _TWIST_FACT_MARKERS):
            retention_score = min(25, retention_score + 3)
        else:
            retention_score -= 4
            warnings.append("Middle scenes could use a sharper twist, number, or emotional contrast to boost watch-through.")

        # Scene pacing & visual subject deduplication
        if scenes:
            prev_vis = ""
            dup_vis = 0
            bad_scenes = 0
            for sc in scenes:
                sc_words = len((sc.get("narration") or "").split())
                if sc_words < 4 or sc_words > 29:
                    bad_scenes += 1
                cur_vis = (sc.get("visual_subject") or "").strip().lower()
                if cur_vis and cur_vis == prev_vis:
                    dup_vis += 1
                prev_vis = cur_vis
            if dup_vis:
                retention_score -= 4
                warnings.append(f"{dup_vis} adjacent scene(s) repeat the same visual_subject.")
            if bad_scenes >= 2:
                retention_score -= 4
                warnings.append(f"{bad_scenes} scene(s) have uneven word length (<4 or >29 words).")

        # --- 4. ENDING & COMMENT ENGAGEMENT SCORE (0..25) ---
        ending_score = 22
        if scenes and len(scenes) >= 2:
            penult_sents = _split_sentences(scenes[-2].get("narration") or "")
            if any(_is_outro_cta_sentence(s) for s in penult_sents):
                ending_score -= 12
                issues.append("Double/Premature Outro detected: Penultimate scene (Scene N-1) contains a follow/subscribe hook.")
                critical_blocks.append("premature_penultimate_outro")

        last_text = (scenes[-1].get("narration") if scenes else (sents[-1] if sents else "")) or ""
        last_sents = _split_sentences(last_text)
        cta_count = sum(1 for s in last_sents if _is_outro_cta_sentence(s))

        # Detect two separate outro sentences even when scenes aren't passed (e.g., Studio full_narration)
        if not scenes and len(sents) >= 2:
            penult_cta = _is_outro_cta_sentence(sents[-2])
            last_cta = _is_outro_cta_sentence(sents[-1])
            if penult_cta and last_cta:
                ending_score -= 12
                issues.append("Double Outro detected: Final two sentences both contain subscribe/follow hooks.")
                critical_blocks.append("double_ending_outro")

        if cta_count >= 2:
            ending_score -= 10
            issues.append("Double Outro detected inside final scene (two subscribe/follow hooks stacked).")
            critical_blocks.append("double_ending_outro")

        if is_dark_mindset:
            if any(w in clean_narr.lower() for w in ("subscribe", "like and follow", "like this video", "part 2")):
                ending_score -= 14
                issues.append("English Noir Short contains spoken 'subscribe/like/part 2' CTA instead of emotional loop.")
                critical_blocks.append("noir_subscribe_cringe")
            has_comment_hook = ("?" in last_text) or any(t in last_text.lower() for t in ("drop", "type", "be honest", "ask yourself"))
            if has_comment_hook:
                ending_score = min(25, ending_score + 3)
            else:
                ending_score -= 5
                warnings.append("Final Noir line lacks a viewer self-reflection/comment mirror prompt.")
        else:
            if is_short and target_duration >= 30 and cta_count == 0:
                warnings.append("Standard 30s+ Short ending is missing a concise CTA or comment trigger.")
                ending_score -= 4

        # Pinned comment strength
        pc_low = (pinned_comment or "").lower().strip()
        if pc_low and any(t in pc_low for t in _PINNED_COMMENT_TRIGGERS) and "what do you think really happened" not in pc_low:
            ending_score = min(25, ending_score + 2)
        elif not pc_low or "what do you think really happened" in pc_low:
            ending_score -= 4
            warnings.append("Pinned comment is missing or too generic to drive 50+ comment replies.")

        # Clamp dimension scores 0..25
        hook_score = max(0, min(25, hook_score))
        clarity_score = max(0, min(25, clarity_score))
        retention_score = max(0, min(25, retention_score))
        ending_score = max(0, min(25, ending_score))

        # --- OPTIONAL LAYER 2: AI CRITIC (only if quota-permitted / requested) ---
        ai_reviewed = False
        if use_ai and (client is not None or os.getenv("GEMINI_API_KEY", "").strip()):
            ai_eval = self._run_ai_critic(
                narration=clean_narr,
                title=title,
                topic=topic,
                language=language,
                is_dark_mindset=is_dark_mindset,
                client=client,
            )
            if ai_eval:
                ai_reviewed = True
                # Blend conservatively (60% deterministic precision + 40% AI nuance)
                hook_score = max(0, min(25, round(0.6 * hook_score + 0.4 * int(ai_eval.get("hook_score", hook_score)))))
                clarity_score = max(0, min(25, round(0.6 * clarity_score + 0.4 * int(ai_eval.get("clarity_score", clarity_score)))))
                retention_score = max(0, min(25, round(0.6 * retention_score + 0.4 * int(ai_eval.get("retention_score", retention_score)))))
                ending_score = max(0, min(25, round(0.6 * ending_score + 0.4 * int(ai_eval.get("ending_score", ending_score)))))
                for ai_iss in ai_eval.get("issues") or []:
                    s_iss = str(ai_iss).strip()
                    if s_iss and s_iss not in issues and len(issues) < 6:
                        warnings.append(f"[AI Critic] {s_iss}")

        total_score = hook_score + clarity_score + retention_score + ending_score
        if critical_blocks:
            total_score = min(total_score, 68)

        passed = (not critical_blocks) and (total_score >= self.MIN_PASS_SCORE)
        verdict = (
            f"Approved ({total_score}/100) — Strong hook, clear subject, crisp 0.90x pacing, and comment-ready ending."
            if passed
            else f"Needs Attention ({total_score}/100) — " + (issues[0] if issues else "Polish hook/ending punch.")
        )

        return {
            "passed": passed,
            "score": total_score,
            "breakdown": {
                "hook": hook_score,
                "clarity": clarity_score,
                "retention": retention_score,
                "ending": ending_score,
            },
            "issues": issues,
            "warnings": warnings,
            "critical_blocks": critical_blocks,
            "fixes_applied": [],
            "word_count": word_count,
            "est_seconds_090x": round(word_count / 2.28, 1) if word_count else 0.0,
            "verdict": verdict,
            "ai_reviewed": ai_reviewed,
        }

    @staticmethod
    def _run_ai_critic(
        narration: str,
        title: str,
        topic: str,
        language: str,
        is_dark_mindset: bool,
        client: Any = None,
    ) -> Optional[Dict[str, Any]]:
        """Run one fast Gemini engagement evaluation; returns None gracefully on offline/429."""
        try:
            from google import genai
            from google.genai import types
            from autotube.scripting.generator import CANDIDATE_MODELS, _parse_model_json

            if client is None:
                api_key = os.getenv("GEMINI_API_KEY", "").strip()
                if not api_key:
                    return None
                client = genai.Client(
                    api_key=api_key,
                    http_options=types.HttpOptions(timeout=8000, retry_options=types.HttpRetryOptions(attempts=1)),
                )

            tone_note = (
                "US English Dark Truth / Dark Psychology Noir Short (@cosmochro): must hit emotionally in the chest within 2s, zero subscribe begging, seamless comment-trigger ending."
                if is_dark_mindset
                else f"Viral {language.upper()} Short: must name explicit concrete subject in first 2 scenes, avoid filler, have a strong 15s twist, and end with 1 crisp CTA/comment hook."
            )
            critic_prompt = (
                f"Evaluate this Shorts script strictly on audience retention and engagement.\n"
                f"Format: {tone_note}\n"
                f"Topic: {topic}\nTitle: {title}\nNarration:\n{narration[:1400]}\n\n"
                'Return STRICT JSON ONLY: {"hook_score": 0-25, "clarity_score": 0-25, "retention_score": 0-25, '
                '"ending_score": 0-25, "issues": ["brief defect strings if any"]}'
            )
            for model_name in CANDIDATE_MODELS[:2]:
                try:
                    resp = client.models.generate_content(
                        model=model_name,
                        contents=critic_prompt,
                        config={"response_mime_type": "application/json"},
                    )
                    parsed = _parse_model_json(getattr(resp, "text", "") or "")
                    if isinstance(parsed, dict) and "hook_score" in parsed:
                        return parsed
                except Exception:
                    continue
        except Exception:
            pass
        return None

    def verify_and_heal_short_script(
        self,
        script: ShortScript,
        *,
        topic: str,
        language: str = "en",
        is_short: bool = True,
        is_dark_mindset: bool = False,
        target_duration: int = 55,
        niche: str = "",
        client: Any = None,
        use_ai_critic: bool = False,
    ) -> Tuple[ShortScript, Dict[str, Any]]:
        """Verify ShortScript, apply deterministic self-heals, run optional 1-shot AI rewrite if needed, and return (script, report)."""
        from autotube.scripting.generator import (
            CANDIDATE_MODELS,
            _is_outro_cta_sentence,
            _parse_model_json,
            ensure_subject_outro_cta,
            generate_polarizing_debate_comment,
        )

        fixes_applied: List[str] = []

        def _scenes_dicts(sc_obj: ShortScript) -> List[Dict[str, Any]]:
            return [
                {"narration": s.narration, "visual_subject": s.visual_subject, "search_keywords": s.search_keywords}
                for s in (sc_obj.scenes or [])
            ]

        def _apply_deterministic_repairs(sc_obj: ShortScript) -> ShortScript:
            # 1. Deduplicate Scene N-1 / Scene N double CTA or enforce Noir 0-CTA
            if is_dark_mindset:
                for sc in sc_obj.scenes:
                    sents = _split_sentences(sc.narration)
                    filtered = [
                        s for s in sents
                        if not any(b in s.lower() for b in ("subscribe", "like and follow", "like this video", "सब्सक्राइब"))
                    ]
                    if len(filtered) < len(sents):
                        sc.narration = " ".join(filtered).strip()
                        fixes_applied.append("Removed cringe subscribe/follow filler from English Noir script.")
                sc_obj.scenes = [s for s in sc_obj.scenes if s.narration.strip()]
                for idx, sc in enumerate(sc_obj.scenes, start=1):
                    sc.scene_number = idx
            else:
                before_cnt = len(sc_obj.scenes)
                before_txt = sc_obj.narration
                sc_obj = ensure_subject_outro_cta(
                    sc_obj, topic, language, is_short=is_short, target_duration=target_duration
                )
                if len(sc_obj.scenes) != before_cnt or sc_obj.narration != before_txt:
                    if len(sc_obj.scenes) < before_cnt:
                        fixes_applied.append("Removed premature Scene N-1 outro hook.")

            # 2. Ensure strong pinned comment
            cur_pc = (getattr(sc_obj, "pinned_comment", "") or "").lower()
            if not cur_pc or "what would you do" in cur_pc or "what do you think really happened" in cur_pc:
                sc_obj.pinned_comment = generate_polarizing_debate_comment(topic, language)
                fixes_applied.append("Upgraded generic pinned comment to polarizing debate trigger.")

            # 3. Hard 0.90x word ceiling trim on bloated Shorts (preserve opening & closing scenes)
            if is_short and sc_obj.scenes:
                hard_cap = 86 if is_dark_mindset else (92 if target_duration < 35 else 134)
                total_w = len(" ".join(s.narration for s in sc_obj.scenes).split())
                while total_w > hard_cap and len(sc_obj.scenes) > 4:
                    # Drop the longest middle filler scene (preserve Scene 1 hook and final 2 scenes)
                    mid_idx = max(range(1, len(sc_obj.scenes) - 2), key=lambda i: len(sc_obj.scenes[i].narration.split()))
                    sc_obj.scenes.pop(mid_idx)
                    for idx, sc in enumerate(sc_obj.scenes, start=1):
                        sc.scene_number = idx
                    total_w = len(" ".join(s.narration for s in sc_obj.scenes).split())
                    if "Trimmed bloated middle scene for 0.90x Shorts duration safety." not in fixes_applied:
                        fixes_applied.append("Trimmed bloated middle scene for 0.90x Shorts duration safety.")

            sc_obj.narration = " ".join(s.narration.strip() for s in sc_obj.scenes if s.narration.strip())
            if sc_obj.scenes:
                sc_obj.hook = sc_obj.scenes[0].narration
            return sc_obj

        script = _apply_deterministic_repairs(script)
        report = self.evaluate(
            script.narration,
            scenes=_scenes_dicts(script),
            topic=topic,
            title=script.title,
            language=language,
            is_short=is_short,
            is_dark_mindset=is_dark_mindset,
            target_duration=target_duration,
            pinned_comment=getattr(script, "pinned_comment", "") or "",
            niche=niche,
            use_ai=use_ai_critic,
            client=client,
        )

        # If critical content defect persists (e.g., nameless creature, weak opening, weak emotion) and Gemini client exists -> 1 rewrite heal
        content_blocks = {"missing_named_entity", "weak_opening_cliche", "weak_emotional_depth", "hindi_language_impurity", "too_short_underfilled"}
        needs_ai_heal = (not report["passed"]) and (
            bool(content_blocks & set(report["critical_blocks"])) or report["score"] < self.MIN_PASS_SCORE
        )

        if needs_ai_heal and client is not None and is_short:
            try:
                from google.genai import types

                defect_summary = "; ".join(report["issues"] or report["warnings"][:2] or ["Weak retention/hook"])
                print_warning(f"🛡️ [ScriptQA] Score {report['score']}/100 ({defect_summary}) — running 1-pass auto-heal rewrite...")
                heal_prompt = (
                    f"Rewrite and fix this ShortScript JSON to score 90+/100 on viewer retention.\n"
                    f"Language: {'100% pure Devanagari Hindi (NO English words)' if language.lower().startswith('hi') else 'English'}.\n"
                    f"Topic: {topic}\n"
                    f"DEFECTS TO FIX IMMEDIATELY:\n- {defect_summary}\n"
                    f"RULES:\n"
                    f"1. Fix the Scene 1 hook so the first 2 seconds hit immediately (ZERO 'Did you know'/'नमस्ते दोस्तों').\n"
                    f"2. Name the EXACT real animal/person/object/phenomenon upfront in Scene 1 or 2 with real facts/numbers.\n"
                    f"3. Keep total words {'60-78 words' if is_dark_mindset else '105-128 words'} (safe at 0.90x voice speed).\n"
                    f"4. {'ZERO subscribe/follow CTA; end on a haunting emotional truth + confession question.' if is_dark_mindset else 'Keep facts through Scene N-1 (NO premature outro!) and end Scene Last with ONE concise CTA only.'}\n"
                    f"Original narration:\n{script.narration}\n"
                )
                for model_name in CANDIDATE_MODELS[:2]:
                    try:
                        resp = client.models.generate_content(
                            model=model_name,
                            contents=heal_prompt,
                            config=types.GenerateContentConfig(
                                response_mime_type="application/json",
                                response_schema=ShortScript,
                                temperature=0.7,
                            ),
                        )
                        healed_data = _parse_model_json(resp.text)
                        cand_script = _apply_deterministic_repairs(ShortScript(**healed_data))
                        cand_report = self.evaluate(
                            cand_script.narration,
                            scenes=_scenes_dicts(cand_script),
                            topic=topic,
                            title=cand_script.title,
                            language=language,
                            is_short=is_short,
                            is_dark_mindset=is_dark_mindset,
                            target_duration=target_duration,
                            pinned_comment=getattr(cand_script, "pinned_comment", "") or "",
                            niche=niche,
                            use_ai=False,
                        )
                        if cand_report["score"] > report["score"]:
                            script = cand_script
                            report = cand_report
                            fixes_applied.append(f"AI self-heal rewrite improved ScriptQA score ({report['score']}/100).")
                            break
                    except Exception:
                        continue
            except Exception:
                pass

        report["fixes_applied"] = list(dict.fromkeys(fixes_applied))
        log_fn = print_success if report["passed"] else print_warning
        log_fn(
            f"🛡️ [ScriptQA] Score {report['score']}/100 "
            f"(Hook {report['breakdown']['hook']}/25 | Clarity {report['breakdown']['clarity']}/25 | "
            f"Retention {report['breakdown']['retention']}/25 | Ending {report['breakdown']['ending']}/25) "
            f"| {report['word_count']}w (~{report['est_seconds_090x']}s @0.90x)"
        )
        return script, report

    def verify_studio_payload(
        self,
        narration: str,
        *,
        title: str = "",
        topic: str = "",
        language: str = "hi",
        is_short: bool = True,
        is_dark_mindset: bool = False,
        target_duration: int = 55,
        pinned_comment: str = "",
        scenes: Optional[List[Dict[str, Any]]] = None,
        auto_fix: bool = True,
        use_ai: bool = False,
    ) -> Tuple[str, str, Dict[str, Any]]:
        """Verify and optionally deterministically repair a Studio/Replica script string.

        Returns: (repaired_narration, repaired_pinned_comment, quality_report)
        """
        from autotube.scripting.generator import _is_outro_cta_sentence, generate_polarizing_debate_comment

        fixes: List[str] = []
        clean_narr = re.sub(r"\s+", " ", (narration or "").strip())
        clean_pinned = (pinned_comment or "").strip()

        if auto_fix and clean_narr:
            sents = _split_sentences(clean_narr)
            if is_dark_mindset:
                kept = [
                    s for s in sents
                    if not any(b in s.lower() for b in ("subscribe", "like and follow", "like this video", "part 2", "सब्सक्राइब"))
                ]
                if len(kept) < len(sents):
                    clean_narr = " ".join(kept).strip()
                    fixes.append("Stripped spoken subscribe/follow filler for Noir loop retention.")
            elif len(sents) >= 2:
                # Collapse duplicate consecutive outro sentences at the end
                if _is_outro_cta_sentence(sents[-2]) and _is_outro_cta_sentence(sents[-1]):
                    sents.pop(-2)
                    clean_narr = " ".join(sents).strip()
                    fixes.append("Removed duplicate ending outro hook.")

            if is_short:
                hard_cap = 84 if is_dark_mindset else (92 if target_duration < 35 else 134)
                if len(clean_narr.split()) > hard_cap:
                    from autotube.media.director_engine import DirectorEngine
                    clean_narr = DirectorEngine()._condense_rule_based(clean_narr, max_words=hard_cap)
                    fixes.append(f"Condensed script to ≤{hard_cap} words for <60s limit at 0.90x speed.")

            if not clean_pinned or "what do you think really happened" in clean_pinned.lower():
                clean_pinned = generate_polarizing_debate_comment(topic or title or clean_narr[:80], language)
                fixes.append("Upgraded pinned comment to high-reply debate trigger.")

        report = self.evaluate(
            clean_narr,
            scenes=scenes,
            topic=topic or title,
            title=title,
            language=language,
            is_short=is_short,
            is_dark_mindset=is_dark_mindset,
            target_duration=target_duration,
            pinned_comment=clean_pinned,
            use_ai=use_ai,
        )
        report["fixes_applied"] = list(dict.fromkeys(fixes))
        return clean_narr, clean_pinned, report
