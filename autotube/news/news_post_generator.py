"""Generates engaging Hindi post captions, breaking news card headlines, and viral polls using Gemini AI."""

import json
import logging
import os
import re
from typing import Any, Dict, Optional

from google import genai
from google.genai import types

from autotube.config import get_config
from autotube.utils.console import print_error, print_info, print_success, print_warning

logger = logging.getLogger(__name__)


class NewsPostGenerator:
    """Creates high-retention Hindi social media posts, headlines, and binary debate polls."""

    def __init__(self):
        self.config = get_config()
        self.api_key = os.getenv("GEMINI_API_KEY") or getattr(self.config, "gemini_api_key", "")
        self.client = None
        if self.api_key:
            try:
                self.client = genai.Client(
                    api_key=self.api_key,
                    http_options=types.HttpOptions(timeout=30000),
                )
            except Exception as e:
                logger.warning(f"Could not initialize Gemini client: {e}")

    def generate_post_content(self, story_data: Dict[str, Any]) -> Dict[str, Any]:
        """Generate headlines for the 1080x1080 card and the complete Facebook post caption."""
        headline_en = story_data.get("headline_en", "")
        summary = story_data.get("summary", "")
        subject = story_data.get("subject", "")
        category = story_data.get("category", "TECH & AI UPDATE")
        tag_hindi = story_data.get("tag_hindi", "ताज़ा टेक अपडेट")
        photo_credit = story_data.get("photo_credit", "Press / Reuters")

        prompt = f"""You are a master journalist and social media editor for CosmoChronicle, crafting viral, prestigious Hindi news cards and Facebook posts on today's BIGGEST breaking trending news across ANY category (India News, World Affairs, Business & Economy, Sports, Technology, AI, Science, Space, Entertainment).

News Details:
- Category: {category}
- English Headline: {headline_en}
- Subject/Person: {subject}
- Summary: {summary}
- Tag: {tag_hindi}
- Photo Credit: {photo_credit}

CRITICAL JOURNALISTIC & ACCURACY RULES:
1. Stay 100% faithful to the real news facts above. NEVER invent fake sensationalism, pseudoscientific conspiracy claims, or report optical illusions as literal reality.
2. The Speaker/Attribution MUST match the category and be a real person, official, reporter, or recognized institution (e.g. — आरबीआई गवर्नर, — इसरो विशेषज्ञ (ISRO Experts), — जेन्सन हुआंग (Jensen Huang), or — न्यूज़ डेस्क (News Desk)), NEVER an inanimate machine or spacecraft!

Your task:
1. Card Headline (For the 1080x1080 image card):
   - Line 1: Catchy breaking news hook in pure Hindi matching today's story (max 6-8 words).
   - Line 2: Crisp punchline in pure Hindi (max 5-7 words).
   - Highlight: Exact word/words in Line 2 to highlight in bright yellow.
   - Speaker/Attribution: Accurate human or institutional source.

2. Complete Facebook Post Caption:
   - Catchy Hindi News Title with red dot / lightning emojis.
   - 3 Engaging Bullet Points breaking down the real news facts in clear Hindi (खबर क्या है? असर क्या होगा?).
   - High-Velocity Binary Debate Poll:
     Ask an intriguing question matching this story's topic where readers answer "1" or "2" in comments.
   - Follow CTA matching the story category: "👉 अपनी राय कमेंट बॉक्स में 1 या 2 लिखकर ज़रूर बताएं! 👇 और हर बड़ी ट्रेंडिंग खबर के लिए @CosmoChronicle पेज को फॉलो करें! 🔔"
   - Official Photo Credit line: "📸 Photo Credit: {photo_credit}"
   - 6-8 Trending Hashtags specifically matching this news category & subject (plus #TrendingNews #HindiNews #CosmoChronicle)

Respond STRICTLY with a valid JSON object matching this schema:
{{
  "card_category": "{category}",
  "card_tag_hindi": "{tag_hindi}",
  "card_headline_line1": "<Line 1 in Hindi>",
  "card_headline_line2": "<Line 2 in Hindi>",
  "card_highlight_text": "<exact text in Line 2 to highlight in yellow>",
  "card_speaker": "<Speaker attribution line>",
  "post_title": "<Catchy headline for post>",
  "post_caption": "<Complete formatted Facebook post text ready to publish>"
}}
"""
        if self.client:
            for model_name in [
                "gemini-flash-lite-latest",
                "gemini-3.5-flash-lite",
                "gemini-3.1-flash-lite",
                "gemini-3-flash-preview",
                "gemini-flash-latest",
                "gemma-4-26b-a4b-it",
            ]:
                try:
                    resp = self.client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            temperature=0.3,
                            response_mime_type="application/json",
                        ),
                    )
                    raw_txt = (resp.text or "").strip()
                    if raw_txt.startswith("```"):
                        raw_txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_txt, flags=re.IGNORECASE).strip()
                    parsed = json.loads(raw_txt)
                    print_success(f"Generated Hindi news post content with {model_name}")
                    return parsed
                except Exception as e:
                    logger.warning(f"Error generating news post with {model_name}: {e}")

        # Pure Devanagari Hindi fallback derived cleanly from today's story category/subject
        # (never stamp untranslated English headlines onto a Hindi graphic card)
        hl_clean = (headline_en or "Global Breaking News Update").strip()
        cat_upper = str(category or "").upper()
        subj_clean = str(subject or "").strip()
        if any(k in cat_upper for k in ("INDIA", "NATIONAL", "POLITICS")):
            line1 = "देश से आज की सबसे बड़ी और चर्चित खबर"
            line2 = "फैसले से जुड़ें करोड़ों भारतीय नागरिक!"
            highlight_word = "करोड़ों भारतीय"
            hi_context = "भारत से जुड़ी यह प्रमुख खबर इस समय देश भर में तेजी से चर्चा में है।"
        elif any(k in cat_upper for k in ("BUSINESS", "MARKET", "ECONOMY")):
            line1 = "बाजार और अर्थव्यवस्था में बड़ी हलचल"
            line2 = "निवेशकों और आम लोगों पर सीधा असर!"
            highlight_word = "सीधा असर"
            hi_context = "आर्थिक और बाजार क्षेत्र से जुड़ी यह अहम खबर विशेषज्ञों के बीच चर्चा का विषय बनी हुई है।"
        elif any(k in cat_upper for k in ("SPORTS", "CRICKET", "IPL")):
            line1 = "खेल जगत से आज की सबसे बड़ी अपडेट"
            line2 = "मैदान के भीतर और बाहर जबरदस्त उत्साह!"
            highlight_word = "जबरदस्त उत्साह"
            hi_context = "खेल जगत की इस ताज़ा घटना ने प्रशंसकों का ध्यान अपनी ओर खींचा है।"
        elif any(k in cat_upper for k in ("TECH", "AI", "ROBOTICS", "CYBER")):
            line1 = "टेक्नोलॉजी और एआई की दुनिया में बड़ा बदलाव"
            line2 = "भविष्य के कामकाज पर पड़ेगा बड़ा असर!"
            highlight_word = "बड़ा असर"
            hi_context = "आधुनिक तकनीक और एआई से जुड़ी यह नई प्रगति तेजी से सुर्ख़ियां बटोर रही है।"
        elif any(k in cat_upper for k in ("SPACE", "SCIENCE", "NASA", "ISRO")):
            line1 = "अंतरिक्ष और विज्ञान जगत की ऐतिहासिक खोज"
            line2 = "वैज्ञानिकों के सामने आए बिल्कुल नए संकेत!"
            highlight_word = "बिल्कुल नए संकेत"
            hi_context = "वैज्ञानिक और अंतरिक्ष अनुसंधान से जुड़ी यह ताज़ा खोज शोधकर्ताओं के लिए बेहद खास मानी जा रही है।"
        else:
            line1 = "दुनिया भर से आज की सबसे बड़ी ताज़ा खबर"
            line2 = "जानिए इस अहम घटना के पीछे का पूरा सच!"
            highlight_word = "पूरा सच"
            hi_context = f"{category.title() if category else 'अंतरराष्ट्रीय'} से जुड़ी यह प्रमुख घटना आज तेजी से ट्रेंड कर रही है।"

        speaker_line = f"— न्यूज़ डेस्क ({subj_clean})" if subj_clean else "— कॉस्मोक्रॉनिकल न्यूज़ डेस्क"
        post_title = f"🔴 {tag_hindi}: {hl_clean}"
        cat_tag = re.sub(r"[^A-Za-z0-9]", "", str(category or "BreakingNews").title()) or "BreakingNews"
        subj_tag = re.sub(r"[^A-Za-z0-9]", "", subj_clean.title())

        return {
            "card_category": category,
            "card_tag_hindi": tag_hindi,
            "card_headline_line1": line1,
            "card_headline_line2": line2,
            "card_highlight_text": highlight_word,
            "card_speaker": speaker_line,
            "post_title": post_title,
            "post_caption": (
                f"{post_title} ⚡\n\n"
                f"🔹 मुख्य खबर: {hl_clean}\n"
                f"🔹 संदर्भ: {hi_context}\n"
                f"🔹 विश्लेषण: इस बड़े घटनाक्रम का असर आने वाले समय में साफ दिखाई दे सकता है।\n\n"
                f"💬 आज का सवाल: क्या यह अपडेट आने वाले समय में बड़ा बदलाव लाएगा?\n"
                f"1: हाँ, बिल्कुल बड़ा बदलाव आएगा\n"
                f"2: नहीं, अभी समय लगेगा\n\n"
                f"👉 अपनी राय कमेंट बॉक्स में 1 या 2 लिखकर ज़रूर बताएं! 👇 "
                f"और हर बड़ी ट्रेंडिंग खबर के लिए @CosmoChronicle पेज को फॉलो करें! 🔔\n\n"
                f"📸 Photo Credit: {photo_credit}\n\n"
                f"#TrendingNews #BreakingNews #CosmoChronicle #{cat_tag} "
                + (f"#{subj_tag} " if subj_tag else "")
                + "#HindiNews #TodayTrending"
            ),
        }
