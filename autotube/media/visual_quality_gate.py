"""Sample video frames and verify scene relevance with Gemini vision."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import shutil
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import imageio_ffmpeg


GEMINI_HTTP_TIMEOUT_MS = int(os.getenv("AUTOTUBE_GEMINI_HTTP_TIMEOUT_MS", "25000"))
_QUOTA_COOLDOWN_SECONDS = int(os.getenv("AUTOTUBE_GEMINI_429_COOLDOWN_SEC", "120"))
_QUOTA_COOLDOWN_LOCK = threading.Lock()
_MODEL_QUOTA_COOLDOWN_UNTIL: Dict[str, float] = {}


class VisualQualityGate:
    """Final frame-level QA. Uses Gemini when GEMINI_API_KEY is present."""

    MODELS = (
        "gemini-3.1-flash-lite",
        "gemini-flash-lite-latest",
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash",
        "gemini-3.8-flash",
        "gemini-3-flash-preview",
    )

    def __init__(self, min_confidence: int = 85, min_coverage: int = 80) -> None:
        self.min_confidence = min_confidence
        self.min_coverage = min_coverage
        self.strict = os.getenv("AUTOTUBE_FRAME_QA_STRICT", "1").lower() in {"1", "true", "yes"}
        self._client = None
        self._live_client_key: Optional[str] = None

    def _get_client(self):
        if self._client is not None:
            return self._client
        key = os.getenv("GEMINI_API_KEY", "").strip()
        if not key:
            try:
                from autotube.config import get_config
                cfg = get_config()
                key = getattr(cfg, "gemini_api_key", "") or ""
            except Exception:
                key = ""
        if not key:
            return None
        try:
            from google import genai
            from google.genai import types
            self._client = genai.Client(
                api_key=key,
                http_options=types.HttpOptions(
                    timeout=GEMINI_HTTP_TIMEOUT_MS,
                    retry_options=types.HttpRetryOptions(attempts=1),
                ),
            )
            self._live_client_key = key[-8:] if len(key) >= 8 else key
        except Exception as exc:
            print(f"[FrameQA] Gemini client initialization failed: {type(exc).__name__}: {exc}")
            self._client = None
            self._live_client_key = None
        return self._client

    def verify(self, asset_path: Path, narration: str, scene_plan: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        path = Path(asset_path)
        if not path.exists() or path.stat().st_size < 5000:
            return {"accepted": False, "confidence": 0, "coverage": 0, "reason": "Invalid asset.", "mode": "local"}

        client = self._get_client()
        if client is None:
            return {
                "accepted": not self.strict,
                "confidence": None,
                "coverage": None,
                "reason": "Gemini vision unavailable.",
                "mode": "metadata_only",
            }

        image_mime_types = {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
        }
        is_still_image = path.suffix.lower() in image_mime_types
        frames = [path] if is_still_image else self._extract_frames(path)
        if not frames:
            return {
                "accepted": not self.strict,
                "confidence": 0,
                "coverage": 0,
                "reason": "No frames could be extracted.",
                "mode": "frame_qa",
            }

        plan = scene_plan or {}
        is_cta_or_outro = False
        def _has_keyword(text: str, kw: str) -> bool:
            if not kw:
                return False
            if all(ord(c) < 128 for c in kw):
                return bool(re.search(rf"(?<![a-z0-9_]){re.escape(kw)}(?![a-z0-9_])", text))
            return kw in text

        lower_narr = narration.lower()
        plan_subj = str(plan.get("subject", "")).lower()
        if (
            any(
                _has_keyword(lower_narr, w)
                for w in (
                    "subscribe",
                    "subscribers",
                    "like",
                    "follow",
                    "bell icon",
                    "bell button",
                    "comment below",
                    "support our channel",
                    "support the channel",
                    "like, subscribe",
                    "like and subscribe",
                    "सब्सक्राइब",
                    "लाइक",
                    "शेयर",
                    "कमेंट",
                    "सपोर्ट",
                    "घंटी",
                )
            )
            or bool(plan.get("is_outro"))
            or any(_has_keyword(plan_subj, w) for w in ("outro", "finale", "grand finale", "cta"))
        ):
            is_cta_or_outro = True

        must_show_list = list(plan.get("must_show", []))
        avoid_list = list(plan.get("avoid", []))

        # Auto-infer strict must_show and avoid if missing or loose based on comprehensive domain rules
        must_show_str = " ".join(str(m) for m in must_show_list)
        combined_context = (
            f"{plan.get('subject', '')} {plan.get('description', '')} {must_show_str} {narration}"
        ).lower()
        human_scene_markers = (
            "scientist", "researcher", "astronaut", "human", "person", "people", "man", "woman",
            "child", "doctor", "observer", "sleep", "sleeping", "asleep", "bed", "bedroom", "dream",
            "blink", "blinking", "eyelid", "eye contact", "eye", "eyes", "pupil", "face", "portrait",
            "speaker", "talking", "conversation", "expression", "body language", "crowd", "audience",
            "meditate", "meditating", "meditation", "warrior", "scribe",
            "वैज्ञानिक", "अंतरिक्ष यात्री", "इंसान", "व्यक्ति", "लोग", "नींद", "सोते", "पलक",
            "आंख", "आँख", "चेहरा", "बातचीत", "वक्ता", "इशारा",
        )
        has_human_subject = any(_has_keyword(combined_context, hk) for hk in human_scene_markers)

        domain_rules = [
            # Comedy, Standup, Talent Shows & Viral Entertainment
            (
                ("comedy", "standup", "stand-up", "latent", "samay", "talent show", "roast", "comedian", "laughter", "stage performance", "judges", "microphone", "comic", "joke", "हंसी", "मजाक", "कॉमेडी", "स्टेज", "शो"),
                "stand-up comedy stage, comedian with microphone performing on stage, comedy show panel, judges desk, audience laughing and clapping, talent show performance",
                ["underwater ocean", "deep sea abyss", "ancient stone temple ruins", "outer space galaxy", "wild animal predator", "sad hospital", "dark graveyard", "nature forest"]
            ),
            # Space & Cosmic Mysteries
            (
                ("space", "star", "pulsar", "galaxy", "nebula", "cluster", "cosmos", "universe", "big bang", "supernova", "black hole", "celestial", "deep space", "antariksh"),
                "authentic deep space, cosmic nebula, stars, glowing galaxy, pulsar beams, astronomical phenomena, celestial motion",
                ["human faces", "actors", "people talking", "indoor rooms", "train cabins", "costumes", "airplanes", "daytime terrestrial", "thunderstorms", "rain", "forests", "modern buildings", "western movies", "gaming", "tabletop"]
            ),
            # Ocean & Deep Sea Abyss
            (
                ("ocean", "sea", "abyss", "marine", "underwater", "trench", "shipwreck", "hydrothermal", "reef", "magnetic rock", "sea floor", "samundar", "sagar"),
                "deep underwater ocean, marine waves, abyss trench, underwater shipwreck, oceanic activity",
                ["mountains", "dry deserts", "people talking", "indoor rooms", "modern cities", "blurry foam", "tabletop", "sunny beach"]
            ),
            # Ancient History, Megaliths, Temples & Subterranean
            (
                ("ancient", "temple", "pyramid", "megalith", "subterranean", "tunnels", "ruins", "archaeology", "excavation", "artifact", "pillar", "cave", "battery", "stone", "mandir", "prachin"),
                "ancient stone architecture, archaeological ruins, authentic historical artifacts, ancient caves or carvings",
                ["modern clothing", "smartphones", "modern people", "cars", "offices", "snow footprints", "toy beads", "modern street"]
            ),
            # Deep Earth & Geology
            (
                ("mantle", "earth core", "geology", "seismic", "mineral", "ringwoodite", "crust", "magma", "bhugarbh"),
                "geological strata, earth cross-section, volcanic molten magma, authentic crystalline mineral formations, seismic waves",
                ["toy beads", "craft tables", "yoga", "kitchen", "household items", "people talking"]
            ),
            # Specific Wildlife species
            (
                ("falcon",),
                "peregrine falcon in nature, hunting, diving or high-speed flight",
                ["airplanes", "passenger jets", "fighter jets", "modern street lights", "electric poles", "cars", "unrelated birds", "kites", "pigeons", "crows", "seagulls", "cages"]
            ),
            (
                ("cheetah",),
                "cheetah sprinting, hunting or prowling in wild nature",
                ["cars", "domestic cats", "modern offices", "cages", "talking heads"]
            ),
            (
                ("snake",),
                "snake or reptile moving in natural habitat",
                ["modern rooms", "kitchens", "talking heads", "cartoons"]
            ),
            (
                ("jellyfish",),
                "bioluminescent jellyfish underwater in ocean",
                ["cooked dishes", "food", "aquarium glare", "talking heads"]
            ),
            (
                ("shark",),
                "shark swimming deep underwater in natural ocean",
                ["aquarium", "food dishes", "talking heads"]
            ),
            (
                ("whale",),
                "whale swimming in open ocean",
                ["aquarium", "boats", "fishing nets"]
            ),
        ]
        for kws, auto_show, auto_avoid in domain_rules:
            if any(_has_keyword(combined_context, kw) for kw in kws):
                if not must_show_list or len(must_show_list) <= 1:
                    must_show_list.append(auto_show)
                filtered_avoid = [
                    a for a in auto_avoid
                    if not (has_human_subject and a in ("human faces", "actors", "people talking"))
                ]
                avoid_list.extend(filtered_avoid)
                break

        if is_cta_or_outro and isinstance(must_show_list, list):
            must_show_list = [
                m for m in must_show_list
                if not any(k in str(m).lower() for k in ("subscribe", "bell", "button", "like", "सब्सक्राइब", "लाइक", "cta"))
            ]
            if not must_show_list and plan.get("subject"):
                clean_subj = str(plan.get("subject"))
                if not any(k in clean_subj.lower() for k in ("subscribe", "bell", "button", "like")):
                    must_show_list = [clean_subj]

        prompt = f"""You are visual QA for a viral scientific & documentary video scene.
EXACT NARRATION: {narration}
TARGET SUBJECT: {plan.get("subject", "")}
MUST SHOW: {json.dumps(must_show_list, ensure_ascii=False)}
MUST AVOID: {json.dumps(avoid_list, ensure_ascii=False)}

{"NOTE ON FINAL RENDERED COMPOSITE SCREENSHOT: This image was captured from the final rendered video, so bottom subtitle pills, top hook banners, and outro Follow/Subscribe banners are OUR OWN intentional UI overlays. Do NOT penalize for those overlays; evaluate ONLY the underlying footage for blankness, proper framing/no cutoff, and 100% match with the narration." if plan.get("is_rendered_composite") else "Judge ONLY the supplied video frames or the supplied still image."}
Guidelines:
- 100% LITERAL ENTITY & SPECIES FIDELITY:
  * Visuals MUST genuinely depict the EXACT TARGET SUBJECT and scene narration. 75% loose match is NOT enough; it must be 100% relevant.
  * If a specific animal species (e.g. Peregrine Falcon, Cheetah, Anaconda, Jellyfish) is targeted:
    The footage MUST depict that EXACT species or its unmistakable close biological equivalent in active nature/flight/hunt.
    Showing an unrelated substitute bird/animal (e.g. a Brahminy kite, seagull, crow, pigeon, or eagle for Peregrine Falcon) is a CRITICAL VIOLATION.
  * For wildlife: The animal must be in nature. Birds perched statically on modern street lights, electric poles, or asphalt roads is a VIOLATION.
- STRICT BAN ON DISTANT SPECKS & TINY SILHOUETTES:
  * The subject MUST be prominent, clearly visible, detailed, and identifiable in the frame (e.g. sharp close-up, dramatic mid-shot, or dynamic action).
  * If the subject is just a tiny, distant, unidentifiable speck or dot in an empty sky or blurry haze, REJECT it immediately ('distant_unidentifiable_speck', confidence < 50).
- STRICT BAN ON BLANK FRAMES, SEVERE CROPPING, SOLID BLACK BARS & WATERMARKS:
  * If the frames show a blank screen, solid dark/navy/black color, empty gradient with no real subject visual, or missing video footage, REJECT IMMEDIATELY ('blank_empty_frame', confidence=0).
  * If the key subject (e.g. a person's eyes, face, or main object) is badly sliced/cut off at the frame edges or absurdly over-zoomed (like a blurry partial ear/nostril), REJECT ('subject_cut_off_or_cropped').
  * REJECT harsh solid black letterbox/pillarbox bars or prominent channel logos/watermarks ('unwanted_borders_or_watermark'). (Note: a full-bleed blurred matching ambient vertical background gently framing an uncropped centered landscape subject IS acceptable as long as there are no solid black bars and the main subject is completely visible and clear!)
  * {"IGNORE AutoTube's own rendered captions/banners described above; reject ONLY if foreign third-party subtitles or watermarks clutter the underlying video." if plan.get("is_rendered_composite") else "REJECT IMMEDIATELY ('burned_in_subtitles_or_text', accepted=false) if the raw clip contains burned-in subtitles, dynamic captions, large centered or lower-third embedded text overlays, speech bubbles, news chyrons, or TikTok/Reels/Shorts watermarks baked onto the video!"}
- STRICT BAN ON LAZY METAPHORS:
  * If the narration uses an analogy or metaphor (e.g. "flies fast like a fighter jet/aircraft", "eyes like a telescope", "mind like a computer"):
    The footage MUST depict the ACTUAL CORE ENTITY (e.g. the falcon in high-speed flight/clouds, the eye, the brain), NOT the modern machine!
    Showing a passenger airplane, jet, or contrail when the subject is a bird/animal is a CRITICAL VIOLATION ('metaphorical_substitution').
- CRITICAL RULE FOR CALL-TO-ACTION (CTA) / OUTRO SCENES:
  If the scene narration or context is an outro or call-to-action (e.g., asking viewers to like, subscribe, follow, share, comment, or support the channel):
  * The raw video footage is NEVER expected to show an animated subscribe button, bell icon, or mouse cursor. Digital graphic overlays and stickers are rendered on top by the video editor.
  * The footage MUST be evaluated as an atmospheric, majestic, or thematic grand finale (e.g. ancient architecture, temple, fort, sunset, deep space, nature landscape, ancient ruins) that fits the overarching theme of the video.
  * DO NOT reject or penalize footage for lacking a subscribe button or bell icon.
  * Accept high-quality thematic finale visuals that fit the topic or historical setting.
- SPECIAL RULE FOR COMEDY, STAND-UP, TALENT SHOWS & VIRAL ENTERTAINMENT:
  * For comedy, standup, talent shows (e.g. India's Got Latent, Samay Raina, comedy club, roasting, judges panel), human performers, comedians on stage with microphones, audience laughing/clapping, and judges reacting ARE 100% VALID, INTENDED, AND EXPECTED!
  * Do NOT reject them as 'unwanted_human_actor'. Accept on-stage comedy performers, laughing crowds, microphone close-ups, and talent show stage settings.
- {"VALID HUMAN SCENE RULE: This scene explicitly depicts a human subject/action (" + str(plan.get("subject", "")) + "). Real people performing that exact action (e.g. sleeping in bed, blinking eyes, talking, looking at camera, scientist/doctor) ARE 100% VALID AND EXPECTED — NEVER reject them under 'unwanted_human_actor'!" if has_human_subject else '''ZERO TOLERANCE ON RANDOM HUMANS / ACTORS IN NON-HUMAN DOCUMENTARY SUBJECTS:
  Unless the narration or target subject explicitly describes a human person, human eyes/sleep/body language, or real interview:
  * NO random actors, movie/TV scenes, people in rooms/trains/offices, or talking heads are permitted for deep space planets, galaxies, deep ocean abyss, or geological rocks.
  * Footage containing random human actors in modern clothes for space, deep ocean abyss, or ancient ruins MUST BE IMMEDIATELY REJECTED with violation 'unwanted_human_actor'.'''}
  * Footage showing toy items (such as plastic/glass beads on a wooden table, craft supplies) for scientific or geological subjects MUST BE REJECTED with violation 'toy_item_mismatch'.
  * Footage showing terrestrial weather (rain, lightning, thunderstorms, forest) for deep space astronomy topics MUST BE REJECTED with violation 'terrestrial_weather_for_space'.
  * Footage showing terrestrial dry mountains for deep ocean abyss topics MUST BE REJECTED with violation 'terrestrial_mountain_for_ocean'.
- Check MUST SHOW and MUST AVOID elements strictly:
  * For astronomy, space, black hole, star, or cosmos topics: footage MUST show authentic cosmic phenomena (deep space, nebulae, stars, planets, galaxies, black hole simulations, celestial motion). DO NOT accept human faces, helmets, visors, modern offices, or terrestrial daytime scenes!
  * For history, mythology, temple, or archaeology topics: footage of ancient stone ruins, temple architecture, archaeological excavations, ancient artifacts, or historical landscapes ARE VALID ACCEPTABLE EVIDENCE for the subject.
  * For nature, geography, science, wildlife, rivers, or Amazon topics: footage of rainforest canopies, rivers, thermal steam, jungle wildlife, reptiles, or deep nature landscapes ARE VALID ACCEPTABLE EVIDENCE for the subject.
  * Check MUST AVOID items strictly: if modern offices, smartphones, irrelevant talking faces, helmets, doorbells, street lights, or airplanes appear in wildlife/temple footage, add them to 'violations'.
- Set accepted to true ONLY when visuals have strong literal semantic bearing on the spoken words and core subject.
Return JSON only:
{{"confidence":0-100,"coverage":0-100,"accepted":true/false,"reason":"one sentence explanation","violations":[]}}
Accept when confidence >= {self.min_confidence}, coverage >= {self.min_coverage}, and there are no violations.
"""

        try:
            frames_for_call = frames
            return self._evaluate_frames_with_prompt(
                client=client,
                path=path,
                frames=frames_for_call,
                is_still_image=is_still_image,
                prompt=prompt,
                is_cta_or_outro=is_cta_or_outro,
            )
        finally:
            if not is_still_image:
                self._cleanup_frames(frames)

    def verify_cinema_clip(
        self,
        asset_path: Path,
        narration: str,
        character_hint: str = "",
        mood: str = "",
    ) -> Dict[str, Any]:
        """Verify cinema/character reaction clips and estimate 9:16 horizontal subject center."""
        path = Path(asset_path)
        if not path.exists() or path.stat().st_size < 5000:
            return {"accepted": False, "confidence": 0, "coverage": 0, "subject_center_x": 0.5, "reason": "Invalid clip.", "mode": "local"}

        client = self._get_client()
        if client is None:
            return {
                "accepted": True,
                "confidence": None,
                "coverage": None,
                "subject_center_x": 0.5,
                "crop_safe": True,
                "reason": "Gemini vision unavailable; allowing local clip.",
                "mode": "metadata_only",
            }

        frames = self._extract_frames(path, count=3)
        if not frames:
            return {"accepted": False, "confidence": 0, "coverage": 0, "subject_center_x": 0.5, "reason": "No frames extracted.", "mode": "cinema_qa"}

        char_low = (character_hint or "").lower().strip()
        actor_identity_rule = ""
        if any(k in char_low for k in ("joker_joaquin", "joaquin", "arthur fleck")):
            actor_identity_rule = (
                "STRICT ACTOR LOCK: Target is ONLY Joaquin Phoenix as Arthur Fleck / Joker (Joker 2019). "
                "REJECT immediately if you see Heath Ledger (2008 Dark Knight scarred Joker), Thomas Shelby, Patrick Bateman, or any other actor!"
            )
        elif any(k in char_low for k in ("joker_heath", "heath", "dark knight")) or char_low == "joker":
            actor_identity_rule = (
                "STRICT ACTOR LOCK: Target is ONLY Heath Ledger as The Joker (The Dark Knight 2008, scarred Glasgow smile). "
                "REJECT immediately if you see Joaquin Phoenix (2019 Joker), Thomas Shelby, Patrick Bateman, or any other actor!"
            )
        elif any(k in char_low for k in ("shelby", "peaky", "cillian")):
            actor_identity_rule = (
                "STRICT ACTOR LOCK: Target is ONLY Cillian Murphy as Thomas Shelby (Peaky Blinders 1920s flat cap/suit). "
                "REJECT immediately if you see ANY Joker, Patrick Bateman, or unrelated actor!"
            )
        elif any(k in char_low for k in ("bateman", "american psycho", "bale")):
            actor_identity_rule = (
                "STRICT ACTOR LOCK: Target is ONLY Christian Bale as Patrick Bateman (American Psycho). "
                "REJECT immediately if you see ANY Joker, Thomas Shelby, or unrelated actor!"
            )

        prompt = f"""You are visual QA for a dark noir English cinematic YouTube Short (9:16 vertical).
SCENE NARRATION: {narration}
TARGET CHARACTER / MOOD: {character_hint or 'dark noir cinema or moody B-roll'} | {mood or 'intense stoic atmosphere'}
{actor_identity_rule}

Evaluate these frames strictly and return JSON only:
{{
  "confidence": 0-100,
  "coverage": 0-100,
  "accepted": true/false,
  "subject_center_x": 0.0-1.0,
  "crop_safe": true/false,
  "has_text_or_watermark": true/false,
  "reason": "short explanation",
  "violations": []
}}

Rules:
- {('Target character strictly matching the ACTOR LOCK above OR dark atmospheric noir scenery IS VALID.' if actor_identity_rule else 'Real movie/cinema characters (Heath Ledger Joker, Joaquin Phoenix Joker, Thomas Shelby, Patrick Bateman) OR dark atmospheric noir scenes ARE EXPECTED AND VALID.')}
- REJECT immediately (accepted=false, add violation) if frames contain burned-in captions/subtitles, TikTok/IG/YouTube channel logos or watermarks, split-screen reaction boxes, cheap fan cosplay, or big black borders.
- 'subject_center_x' must be the horizontal center (0.0 left edge to 1.0 right edge) of the primary actor's face/head (or 0.5 if centered/landscape).
- 'crop_safe' must be true ONLY if cropping to a 9:16 vertical slice centered at 'subject_center_x' fits the primary subject cleanly without slicing off half their face or leaving an awkward two-shot edge split.
- Accept when confidence >= 78, coverage >= 75, has_text_or_watermark == false, crop_safe == true, and violations is empty.
"""
        try:
            res = self._evaluate_frames_with_prompt(
                client=client,
                path=path,
                frames=frames,
                is_still_image=False,
                prompt=prompt,
                is_cta_or_outro=False,
                min_conf_override=78,
                min_cov_override=75,
                extra_fields=True,
            )
            res.setdefault("subject_center_x", 0.5)
            res.setdefault("crop_safe", True)
            if res.get("has_text_or_watermark"):
                res["accepted"] = False
            if res.get("mode") in ("frame_qa_transient_error", "frame_qa_error"):
                res["accepted"] = True
            return res
        finally:
            self._cleanup_frames(frames)

    def verify_cropped_vertical_frame(self, asset_path: Path, subject_desc: str = "") -> Dict[str, Any]:
        """Pass-2 QA on already-cropped 9:16 footage to ensure faces and safe caption zones fit cleanly."""
        path = Path(asset_path)
        if not path.exists() or path.stat().st_size < 5000:
            return {"accepted": False, "reason": "Cropped file missing.", "mode": "post_crop_qa"}

        client = self._get_client()
        if client is None:
            return {"accepted": True, "adjust_center_x": None, "reason": "Vision offline; assumed fit.", "mode": "metadata_only"}

        is_img = path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
        frames = [path] if is_img else self._extract_frames(path, count=2)
        if not frames:
            return {"accepted": False, "reason": "No post-crop frames.", "mode": "post_crop_qa"}

        prompt = f"""Inspect these ALREADY-CROPPED 9:16 vertical YouTube Shorts frames ({subject_desc or 'cinema/noir subject'}).
Check if framing fits cleanly for mobile viewing:
- Are face, eyes, or head cut off at the left, right, or top edge?
- Is there any black bar, watermark, or unreadable blurry stretch?
- Is the main subject safely framed so bottom-lower subtitles (bottom 28%) don't cover their eyes?

Return JSON only:
{{"confidence":0-100,"coverage":0-100,"accepted":true/false,"adjust_center_x":0.5,"reason":"one short sentence","violations":[]}}
"""
        try:
            res = self._evaluate_frames_with_prompt(
                client=client,
                path=path,
                frames=frames,
                is_still_image=is_img,
                prompt=prompt,
                is_cta_or_outro=False,
                min_conf_override=75,
                min_cov_override=75,
                extra_fields=True,
            )
            if res.get("mode") in ("frame_qa_transient_error", "frame_qa_error"):
                res["accepted"] = True
            return res
        finally:
            if not is_img:
                self._cleanup_frames(frames)

    @staticmethod
    def detect_letterbox_crop(asset_path: Path) -> Optional[str]:
        """Detect black letterbox/pillarbox margins using FFmpeg cropdetect."""
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        try:
            proc = subprocess.run(
                [ffmpeg, "-hide_banner", "-ss", "0.3", "-t", "2.0", "-i", str(asset_path), "-vf", "cropdetect=24:16:0", "-f", "null", "-"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=15,
            )
            crops = re.findall(r"crop=(\d+:\d+:\d+:\d+)", proc.stderr or "")
            return crops[-1] if crops else None
        except Exception:
            return None

    @staticmethod
    def _cleanup_frames(frames: List[Path]) -> None:
        for p in frames:
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
        if frames:
            try:
                shutil.rmtree(frames[0].parent, ignore_errors=True)
            except Exception:
                pass

    def _evaluate_frames_with_prompt(
        self,
        client: Any,
        path: Path,
        frames: List[Path],
        is_still_image: bool,
        prompt: str,
        is_cta_or_outro: bool,
        min_conf_override: Optional[int] = None,
        min_cov_override: Optional[int] = None,
        extra_fields: bool = False,
    ) -> Dict[str, Any]:
        """Shared Gemini Vision evaluation with quota cooldown handling."""
        image_mime_types = {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
        }
        try:
            from google.genai import types

            contents: List[Any] = [
                types.Part.from_bytes(
                    data=p.read_bytes(),
                    mime_type=(
                        image_mime_types.get(path.suffix.lower(), "image/jpeg")
                        if is_still_image
                        else "image/jpeg"
                    ),
                )
                for p in frames
            ]
            contents.append(prompt)

            last_err: Optional[Exception] = None
            is_transient_error = False
            req_conf = min_conf_override if min_conf_override is not None else self.min_confidence
            req_cov = min_cov_override if min_cov_override is not None else self.min_coverage

            for idx_m, model in enumerate(self.MODELS):
                cooldown_key = f"{self._live_client_key}:{model}" if self._live_client_key else None
                if cooldown_key:
                    with _QUOTA_COOLDOWN_LOCK:
                        until_ts = _MODEL_QUOTA_COOLDOWN_UNTIL.get(cooldown_key, 0.0)
                    if time.time() < until_ts:
                        is_transient_error = True
                        continue
                try:
                    response = client.models.generate_content(
                        model=model,
                        contents=contents,
                        config={"response_mime_type": "application/json"},
                    )
                    raw = (response.text or "").strip()
                    data = self._parse_json(raw)
                    confidence = int(data.get("confidence", 0))
                    coverage = int(data.get("coverage", 0))
                    violations = data.get("violations") or []
                    if is_cta_or_outro:
                        if violations:
                            violations = [
                                v for v in violations
                                if not any(k in str(v).lower() for k in ("subscribe", "bell", "button", "like", "cta", "call to action", "icon"))
                            ]
                        reason_low = str(data.get("reason", "")).lower()
                        if not bool(data.get("accepted", False)) and any(
                            k in reason_low for k in ("subscribe", "bell", "button", "like", "cta", "call to action")
                        ):
                            if not violations and confidence >= 60:
                                data["accepted"] = True
                    accepted = (
                        bool(data.get("accepted", False))
                        and confidence >= req_conf
                        and coverage >= req_cov
                        and not violations
                    )
                    out: Dict[str, Any] = {
                        "accepted": accepted,
                        "confidence": confidence,
                        "coverage": coverage,
                        "reason": str(data.get("reason", "")),
                        "violations": violations,
                        "frame_count": len(frames),
                        "mode": "frame_qa",
                        "model": model,
                    }
                    if extra_fields:
                        for extra_key in ("subject_center_x", "crop_safe", "has_text_or_watermark", "adjust_center_x"):
                            if extra_key in data:
                                out[extra_key] = data[extra_key]
                    return out
                except Exception as exc:
                    last_err = exc
                    err_str = str(exc).lower()
                    is_quota_429 = any(k in err_str for k in ("429", "resource_exhausted", "quota"))
                    if is_quota_429 or any(k in err_str for k in ("503", "unavailable", "timeout", "timed out")):
                        is_transient_error = True
                    if is_quota_429 and cooldown_key:
                        with _QUOTA_COOLDOWN_LOCK:
                            _MODEL_QUOTA_COOLDOWN_UNTIL[cooldown_key] = time.time() + _QUOTA_COOLDOWN_SECONDS
                    print(f"[FrameQA] Gemini model {model} failed: {type(exc).__name__}: {exc}")
                    if not is_quota_429 and idx_m + 1 < len(self.MODELS):
                        time.sleep(0.25)
                    continue
        except Exception as outer_exc:
            last_err = outer_exc
            is_transient_error = False

        if is_transient_error:
            return {
                "accepted": not self.strict,
                "confidence": None,
                "coverage": None,
                "reason": f"Gemini vision service transiently unavailable ({type(last_err).__name__ if last_err else '503/timeout'}).",
                "mode": "frame_qa_transient_error",
            }

        return {
            "accepted": not self.strict,
            "confidence": None,
            "coverage": None,
            "reason": f"Frame QA failed: {type(last_err).__name__ if last_err else 'unknown'}",
            "mode": "frame_qa_error",
        }

    @staticmethod
    def _parse_json(raw: str) -> Dict[str, Any]:
        text = (raw or "").strip()
        fence = chr(96) * 3
        if fence in text:
            parts = text.split(fence)
            for part in parts:
                part = part.strip()
                if part.startswith("json"):
                    part = part[4:].strip()
                if part.startswith("{") and part.endswith("}"):
                    text = part
                    break
        elif text.startswith(fence + "json"):
            text = text[len(fence) + 4:].split(fence, 1)[0].strip()
        elif text.startswith(fence):
            text = text[len(fence):].split(fence, 1)[0].strip()

        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start:end + 1]

        # Strip trailing commas right before closing brace or bracket
        cleaned = re.sub(r",\s*([}\]])", r"\1", text)
        try:
            return json.loads(cleaned)
        except Exception:
            pass

        # Regex fallback to extract expected fields
        conf_m = re.search(r'"confidence"\s*:\s*(\d+)', text)
        cov_m = re.search(r'"coverage"\s*:\s*(\d+)', text)
        acc_m = re.search(r'"accepted"\s*:\s*(true|false)', text, re.IGNORECASE)
        reason_m = re.search(r'"reason"\s*:\s*"([^"\\]*(?:\\.[^"\\]*)*)"', text)
        if not reason_m:
            reason_m = re.search(r'"reason"\s*:\s*"([^"]+)"', text)

        if conf_m or cov_m or acc_m:
            return {
                "confidence": int(conf_m.group(1)) if conf_m else 0,
                "coverage": int(cov_m.group(1)) if cov_m else 0,
                "accepted": acc_m.group(1).lower() == "true" if acc_m else False,
                "reason": reason_m.group(1) if reason_m else "",
                "violations": [],
            }

        return json.loads(text)

    @staticmethod
    def _probe_duration(asset_path: Path) -> float:
        """Read media duration from ffmpeg metadata without a separate ffprobe dependency."""
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        try:
            proc = subprocess.run(
                [ffmpeg, "-hide_banner", "-i", str(asset_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=15,
            )
            text_out = proc.stderr or ""
            match = re.search(r"Duration: (\d+):(\d+):(\d+)(?:\.(\d+))?", text_out)
            if not match:
                return 0.0
            hours, minutes, seconds = (int(match.group(i)) for i in range(1, 4))
            fraction = match.group(4) or "0"
            return hours * 3600 + minutes * 60 + seconds + float("0." + fraction)
        except Exception:
            return 0.0

    @classmethod
    def _extract_frames(cls, asset_path: Path, count: int = 4) -> List[Path]:
        """Sample frames across the whole clip, not just the opening seconds."""
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        temp_dir = Path(tempfile.mkdtemp(prefix="autotube_frameqa_"))
        duration = cls._probe_duration(asset_path)
        if duration <= 0:
            positions = [0.5 + i * 0.8 for i in range(count)]
        else:
            positions = [
                max(0.0, min(duration - 0.15, duration * fraction))
                for fraction in (0.10, 0.35, 0.65, 0.90)
            ][:count]

        outputs: List[Path] = []
        for index, position in enumerate(positions):
            output = temp_dir / f"frame_{index:02d}.jpg"
            cmd = [
                ffmpeg, "-hide_banner", "-loglevel", "error",
                "-ss", f"{position:.3f}", "-i", str(asset_path),
                "-frames:v", "1", "-vf", "scale=512:-1:force_original_aspect_ratio=decrease",
                "-q:v", "4", "-y", str(output)
            ]
            try:
                subprocess.run(
                    cmd,
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    timeout=15,
                )
            except Exception:
                continue
            if output.exists() and output.stat().st_size > 1000:
                outputs.append(output)

        return outputs
