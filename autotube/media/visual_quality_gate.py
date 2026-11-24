"""Sample video frames and verify scene relevance with Gemini vision."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import shutil
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import imageio_ffmpeg


GEMINI_HTTP_TIMEOUT_MS = int(os.getenv("AUTOTUBE_GEMINI_HTTP_TIMEOUT_MS", "60000"))


class VisualQualityGate:
    """Final frame-level QA. Uses Gemini when GEMINI_API_KEY is present."""

    MODELS = (
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-flash-lite-latest",
        "gemini-3.5-flash",
        "gemini-3.8-flash",
        "gemini-3-flash-preview",
    )

    def __init__(self, min_confidence: int = 85, min_coverage: int = 80) -> None:
        self.min_confidence = min_confidence
        self.min_coverage = min_coverage
        self.strict = os.getenv("AUTOTUBE_FRAME_QA_STRICT", "1").lower() in {"1", "true", "yes"}
        self._client = None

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
                    retry_options=types.HttpRetryOptions(attempts=3),
                ),
            )
        except Exception as exc:
            print(f"[FrameQA] Gemini client initialization failed: {type(exc).__name__}: {exc}")
            self._client = None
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
        lower_narr = narration.lower()
        plan_subj = str(plan.get("subject", "")).lower()
        if (
            any(
                w in lower_narr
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
            or any(w in plan_subj for w in ("outro", "finale", "grand finale", "cta"))
        ):
            is_cta_or_outro = True

        must_show_list = list(plan.get("must_show", []))
        avoid_list = list(plan.get("avoid", []))

        # Auto-infer strict must_show and avoid if missing or loose based on comprehensive domain rules
        combined_context = (str(plan.get("subject", "")) + " " + str(plan.get("description", "")) + " " + narration).lower()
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
            if any(kw in combined_context for kw in kws):
                if not must_show_list or len(must_show_list) <= 1:
                    must_show_list.append(auto_show)
                avoid_list.extend(auto_avoid)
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

Judge ONLY the supplied video frames or the supplied still image.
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
- STRICT BAN ON LETTERBOXING & WATERMARKS:
  * Footage MUST fill the full screen cleanly. Any footage with black bars, blurry top/bottom letterbox bars, or prominent channel watermarks/logos MUST BE REJECTED ('unwanted_borders_or_watermark').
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
- ZERO TOLERANCE ON RANDOM HUMANS / ACTORS IN DOCUMENTARY & SCIENCE SUBJECTS:
  Unless the narration or target subject explicitly describes a named human person, real interview, or living creator:
  * NO random actors, movie/TV scenes, people in rooms/trains/offices, or talking heads are permitted.
  * Footage containing human actors, random people walking in modern clothes, or costumes for space, deep ocean, geology, or ancient ruins MUST BE IMMEDIATELY REJECTED with violation 'unwanted_human_actor'.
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
            for model in self.MODELS:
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
                    # Strictly require meeting thresholds and absence of violations
                    accepted = (
                        bool(data.get("accepted", False))
                        and confidence >= self.min_confidence
                        and coverage >= self.min_coverage
                        and not violations
                    )
                    return {
                        "accepted": accepted,
                        "confidence": confidence,
                        "coverage": coverage,
                        "reason": str(data.get("reason", "")),
                        "violations": violations,
                        "frame_count": len(frames),
                        "mode": "frame_qa",
                        "model": model,
                    }
                except Exception as exc:
                    last_err = exc
                    err_str = str(exc).lower()
                    if any(k in err_str for k in ("503", "unavailable", "timeout", "timed out", "429", "resource_exhausted", "quota")):
                        is_transient_error = True
                    print(f"[FrameQA] Gemini model {model} failed: {type(exc).__name__}: {exc}")
                    time.sleep(1.0)
                    continue
        finally:
            # A still image is an input asset and must never be removed by QA cleanup.
            if not is_still_image:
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
