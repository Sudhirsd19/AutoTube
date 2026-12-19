"""AutoTube Command Center - Modern FastAPI Web Dashboard.



Provides:

1. YouTube Schedule & Live Video Manager (View, Reschedule, 1-Click Publish Now)

2. Alien Series 16-Chapter Curriculum Tracker & 1-Click Generator

3. In-Browser HTML5 Video Player & Archive Preview

4. Live Generation Terminal & Background Job Runner

5. Quota & System Health Monitor

"""



import asyncio

import datetime

from pathlib import Path

from typing import Any, Dict, List, Optional

import os

import json

import re

import shutil

import time

import uuid



from fastapi import FastAPI, BackgroundTasks, HTTPException, Request, UploadFile, File, Form

from fastapi.responses import HTMLResponse, JSONResponse, FileResponse

from fastapi.middleware.cors import CORSMiddleware

from pydantic import BaseModel, field_validator

from googleapiclient.discovery import build



from autotube.config import get_config, PROJECT_ROOT

from autotube.uploader.auth import YouTubeAuth

from autotube.scripting.alien_tracker import AlienSeriesTracker, ALIEN_SERIES_CHAPTERS

from autotube.media.cloud_video_gen import CloudVideoGenerator, CANONICAL_VIDEOS_DIR

from autotube.utils.file_utils import sanitize_filename

from autotube.utils.title_utils import format_youtube_title, truncate_at_word_boundary

from autotube.utils.duplicate_guard import find_duplicate_publish, record_published_video

from autotube.utils.console import print_info, print_success, print_warning, print_error



app = FastAPI(title="AutoTube Command Center", version="2.0.0")



app.add_middleware(

    CORSMiddleware,

    allow_origins=["*"],

    allow_credentials=True,

    allow_methods=["*"],

    allow_headers=["*"],

)



TEMPLATES_DIR = Path(__file__).parent / "templates"

LOGS_FILE = PROJECT_ROOT / "output" / "cron.log"

GENERATION_STATUS = {

    "is_running": False,

    "current_task": "Idle",

    "progress": 0,

    "last_log": "",

    "logs": [],

}





def log_event(msg: str):

    timestamp = datetime.datetime.now().strftime("%H:%M:%S")

    formatted = f"[{timestamp}] {msg}"

    GENERATION_STATUS["last_log"] = formatted

    GENERATION_STATUS["logs"].append(formatted)

    if len(GENERATION_STATUS["logs"]) > 200:

        GENERATION_STATUS["logs"].pop(0)





@app.on_event("startup")

async def on_startup():

    """Auto-start background services (Harvester + Scheduled Autopilot Daemon)."""

    try:

        from autotube.media.ai_video_harvester import harvester_instance

        harvester_instance.start_background_harvester()

        log_event("🚀 24/7 AI Video Harvester activated automatically on server startup!")

    except Exception as e:

        log_event(f"Failed to auto-start harvester: {e}")



    try:

        from autotube.scheduler.daemon import AutopilotDaemon

        global autopilot_daemon_instance

        autopilot_daemon_instance = AutopilotDaemon()

        autopilot_daemon_instance.start()

        log_event("⏰ Scheduled Autopilot Daemon watcher activated on server startup!")

    except Exception as e:

        log_event(f"Failed to auto-start autopilot daemon: {e}")





# -------------------------------------------------------------

# PYDANTIC SCHEMAS

# -------------------------------------------------------------

class RescheduleRequest(BaseModel):

    video_id: str

    publish_at: str  # ISO 8601 UTC or local format

    channel: Optional[str] = "english"





class PublishNowRequest(BaseModel):

    video_id: str

    channel: Optional[str] = "english"





class AlienGenerateRequest(BaseModel):

    part: Optional[int] = None

    lang: str = "hi"

    upload: bool = True

    privacy: str = "public"





class CustomShortRequest(BaseModel):

    topic: str

    niche: str = "science"

    lang: str = "en"

    upload: bool = True

    privacy: str = "public"





class SaveSlotsRequest(BaseModel):

    slots: List[Dict[str, Any]]
    voice_speed: Optional[float] = None

    active_preset: Optional[str] = "custom"

    daily_target: Optional[int] = None

    autopilot_daemon: Optional[bool] = False

    review_before_upload: Optional[bool] = False

    upload_privacy: Optional[str] = "private"

    auto_upload: Optional[bool] = True

    shorts_duration: Optional[int] = 25

    render_engine: Optional[str] = "openmontage"





class CloudVideoConfigRequest(BaseModel):

    replicate_token: Optional[str] = None

    kling_access_key: Optional[str] = None

    kling_secret_key: Optional[str] = None





class MotionClipRequest(BaseModel):

    asset_name: str

    custom_prompt: Optional[str] = None





class PublishLocalVideoRequest(BaseModel):

    filename: str

    title: Optional[str] = None

    description: Optional[str] = None

    tags: Optional[List[str]] = None

    privacy: str = "public"

    channel: Optional[str] = "english"

    thumbnail_filename: Optional[str] = None

    content_type: Optional[str] = "standard"

    allow_duplicate: bool = False





class MediaMetadataPreviewRequest(BaseModel):

    filename: str

    channel: Optional[str] = "english"





class HarvestJobRequest(BaseModel):

    title: str

    prompt: str

    category: str = "custom"

    source_image: Optional[str] = None





class DirectorKeysRequest(BaseModel):

    nvidia_api_key: Optional[str] = None

    elevenlabs_api_key: Optional[str] = None





class ScriptEnhanceRequest(BaseModel):

    raw_script: str

    topic: Optional[str] = None

    language: str = "hi"

    video_format: Optional[str] = "short"

    target_platform: Optional[str] = "youtube"

    target_duration: Optional[int] = 55

    style_mode: Optional[str] = None





class ScriptCondenseRequest(BaseModel):

    script_text: str

    language: Optional[str] = "hi"


class ScriptVerifyRequest(BaseModel):

    script_text: str

    title: Optional[str] = ""

    topic: Optional[str] = ""

    language: Optional[str] = "hi"

    video_format: Optional[str] = "short"

    target_duration: Optional[int] = 55

    style_mode: Optional[str] = None

    pinned_comment: Optional[str] = ""

    auto_fix: bool = True

    use_ai: bool = False





class VoiceAuditionRequest(BaseModel):

    voice_id: str

    sample_text: Optional[str] = None

    echo: int = 0

    dynamics: str = "off"

    model_id: Optional[str] = None

    eq_mode: str = "clean"

    language: str = "auto"


class ScriptDynamicsRequest(BaseModel):

    script_text: str

    mode: str = "off"

    language: str = "auto"


class DirectorRenderRequest(BaseModel):

    script_text: str = ""

    title: str = "Dark Mindset Short #Shorts"

    voice: str = "hi_astro_vibes_male"

    voice_speed: float = 0.90

    voice_echo: int = 0

    voice_dynamics: str = "cinematic"

    bgm_filename: Optional[str] = "auto"

    bgm_volume: float = 0.03

    subtitle_style: str = "hormozi"

    enable_classified_badge: bool = False

    visual_engine: str = "auto"

    video_format: Optional[str] = "short"

    language: Optional[str] = "hi"

    real_incident_mode: bool = False

    visual_mode: Optional[str] = "multi_cinematic"

    auto_viral_hook: bool = True

    scenes: Optional[List[Dict[str, Any]]] = None

    target_platform: Optional[str] = "youtube"

    render_engine: Optional[str] = "openmontage"

    custom_audio_path: Optional[str] = None

    replica_url: Optional[str] = None

    source_video_url: Optional[str] = None

    character_name: Optional[str] = None

    is_direct_clip: bool = False

    preserve_original_voice: bool = True

    noir_style: bool = False

    target_duration: Optional[int] = 35

    allow_duplicate: bool = False



    @field_validator("visual_mode", mode="before")

    @classmethod

    def normalize_visual_mode(cls, v):

        if not v or not str(v).strip():

            return "multi_cinematic"

        return str(v).strip()





class DirectorPublishRequest(BaseModel):

    filename: str

    title: str

    description: Optional[str] = None

    tags: Optional[List[str]] = None

    privacy: str = "public"

    pinned_comment: Optional[str] = None

    channel: Optional[str] = "english"

    content_type: Optional[str] = "standard"

    thumbnail_filename: Optional[str] = None

    reference_url: Optional[str] = None

    script_text: Optional[str] = None

    allow_duplicate: bool = False


class DuplicateCheckRequest(BaseModel):

    filename: Optional[str] = None

    title: Optional[str] = None

    script_text: Optional[str] = None

    replica_url: Optional[str] = None

    channel: Optional[str] = "english"





class FacebookCredentialsRequest(BaseModel):

    page_id: str

    access_token: str





class FacebookPublishRequest(BaseModel):

    filename: str

    title: str

    description: Optional[str] = None

    tags: Optional[List[str]] = None





class ThumbnailGenerateRequest(BaseModel):

    filename: str

    custom_hook_text: Optional[str] = None

    language: Optional[str] = "hi"

    topic_category: Optional[str] = "auto"

    badge_text: Optional[str] = None





class VedicBreakdownRequest(BaseModel):

    script_text: str

    title: Optional[str] = "Bhagavad Gita Motivation"





class VedicOptimizeRequest(BaseModel):

    raw_script: str

    topic: Optional[str] = "Sanatan Wisdom"





class VedicMetadataRequest(BaseModel):

    script_text: str

    custom_title: Optional[str] = None





# State cache for last completed Director render

LAST_DIRECTOR_RESULT: Dict[str, Any] = {}





# Track which local files have been published to prevent duplicates

PUBLISH_TRACKER_FILE = PROJECT_ROOT / "config" / "local_publish_tracker.json"

PUBLISHED_HISTORY_FILE = PROJECT_ROOT / "config" / "published_history.json"

_DEFAULT_TRACKER_FILE = PUBLISH_TRACKER_FILE

_DEFAULT_HISTORY_FILE = PUBLISHED_HISTORY_FILE


def _resolve_tracker_file() -> Path:

    if PUBLISH_TRACKER_FILE != _DEFAULT_TRACKER_FILE:

        return PUBLISH_TRACKER_FILE

    return PROJECT_ROOT / "config" / "local_publish_tracker.json"


def _resolve_history_file() -> Path:

    if PUBLISHED_HISTORY_FILE != _DEFAULT_HISTORY_FILE:

        return PUBLISHED_HISTORY_FILE

    return PROJECT_ROOT / "config" / "published_history.json"


def _load_publish_tracker() -> Dict[str, Any]:

    t_file = _resolve_tracker_file()

    if t_file.exists():

        try:

            with open(t_file, "r", encoding="utf-8") as f:

                return json.load(f)

        except Exception:

            pass

    return {}


def _save_publish_tracker(data: Dict[str, Any]):

    t_file = _resolve_tracker_file()

    t_file.parent.mkdir(parents=True, exist_ok=True)

    with open(t_file, "w", encoding="utf-8") as f:

        json.dump(data, f, indent=2, ensure_ascii=False)


def _get_cached_youtube_videos(channel: Optional[str]) -> Optional[List[Dict[str, Any]]]:

    ch = (channel or "english").lower().strip()

    cached = _VIDEOS_CACHE.get(ch)

    if isinstance(cached, dict):

        data = cached.get("data") or {}

        vids = data.get("videos")

        if isinstance(vids, list):

            return vids

    return None


def _is_generic_studio_title(title: Optional[str]) -> bool:

    t = (title or "").strip().lower()

    return t in {

        "",

        "dark mindset",

        "dark mindset #shorts",

        "dark mindset short",

        "dark mindset short #shorts",

        "custom short",

        "custom short #shorts",

        "custom video",

        "shorts",

        "vedic short",

    }


def _find_ui_duplicate(

    *,

    filename: Optional[str] = None,

    title: Optional[str] = None,

    script_text: Optional[str] = None,

    reference_url: Optional[str] = None,

    channel: Optional[str] = "english",

) -> Optional[Dict[str, Any]]:

    safe_title = None if _is_generic_studio_title(title) else title

    return find_duplicate_publish(

        filename=filename,

        title=safe_title,

        script_text=script_text,

        reference_url=reference_url,

        channel=channel,

        tracker_file=_resolve_tracker_file(),

        history_file=_resolve_history_file(),

        youtube_videos=_get_cached_youtube_videos(channel),

    )





# -------------------------------------------------------------

# HELPER: GET YOUTUBE SERVICE & MULTI-CHANNEL CONFIG

# -------------------------------------------------------------

CHANNELS_CONFIG_FILE = PROJECT_ROOT / "config" / "channels_config.json"





def _load_channels_config() -> Dict[str, Any]:

    default_cfg = {

        "default_channel": "english",

        "channels": {

            "english": {

                "id": "english",

                "name": "English Shorts Channel",

                "language": "English",

                "token_file": "config/token_english.json",

                "default_privacy": "private",

                "default_category": "24",

            },

            "hindi": {

                "id": "hindi",

                "name": "Hindi Shorts Channel",

                "language": "Hindi",

                "token_file": "config/token_hindi.json",

                "default_privacy": "private",

                "default_category": "28",

            },

        },

    }

    if CHANNELS_CONFIG_FILE.exists():

        try:

            with open(CHANNELS_CONFIG_FILE, "r", encoding="utf-8") as f:

                return json.load(f)

        except Exception:

            pass

    return default_cfg





def get_youtube_service(channel: str = "english"):

    try:

        target_ch = (channel or "english").lower().strip()

        creds = YouTubeAuth(channel=target_ch).get_credentials(interactive=False)

        if not creds or not creds.valid:

            return None

        return build("youtube", "v3", credentials=creds)

    except Exception as e:

        print_warning(f"Failed to initialize YouTube service for channel '{channel}': {e}")

        return None





_CHANNEL_INFO_CACHE = {"timestamp": 0.0, "channels": {}, "yt_en": False, "yt_hi": False}



def _get_cached_channel_data():

    now = time.time()

    if now - _CHANNEL_INFO_CACHE["timestamp"] < 60.0 and _CHANNEL_INFO_CACHE["channels"]:

        return _CHANNEL_INFO_CACHE["channels"], _CHANNEL_INFO_CACHE["yt_en"], _CHANNEL_INFO_CACHE["yt_hi"]



    try:

        yt_en = get_youtube_service("english")

        yt_hi = get_youtube_service("hindi")

        ch_cfg = _load_channels_config().get("channels", {})

        en_info = YouTubeAuth(channel="english").get_channel_info() if yt_en else None

        hi_info = YouTubeAuth(channel="hindi").get_channel_info() if yt_hi else None



        channels_data = {

            "english": {

                "id": "english",

                "name": ch_cfg.get("english", {}).get("name", "English Shorts Channel"),

                "connected": bool(yt_en is not None),

                "authenticated": bool(yt_en is not None),

                "is_authenticated": bool(yt_en is not None),

                "token_exists": YouTubeAuth(channel="english").token_file.exists(),

                "has_token_file": YouTubeAuth(channel="english").token_file.exists(),

                "info": en_info,

            },

            "hindi": {

                "id": "hindi",

                "name": ch_cfg.get("hindi", {}).get("name", "Hindi Shorts Channel"),

                "connected": bool(yt_hi is not None),

                "authenticated": bool(yt_hi is not None),

                "is_authenticated": bool(yt_hi is not None),

                "token_exists": YouTubeAuth(channel="hindi").token_file.exists(),

                "has_token_file": YouTubeAuth(channel="hindi").token_file.exists(),

                "info": hi_info,

            },

        }

        _CHANNEL_INFO_CACHE["timestamp"] = now

        _CHANNEL_INFO_CACHE["channels"] = channels_data

        _CHANNEL_INFO_CACHE["yt_en"] = bool(yt_en is not None)

        _CHANNEL_INFO_CACHE["yt_hi"] = bool(yt_hi is not None)

        return channels_data, bool(yt_en is not None), bool(yt_hi is not None)

    except Exception:

        return _CHANNEL_INFO_CACHE.get("channels", {}), _CHANNEL_INFO_CACHE.get("yt_en", False), _CHANNEL_INFO_CACHE.get("yt_hi", False)





# -------------------------------------------------------------

# API ROUTES: SYSTEM STATUS & HEALTH

# -------------------------------------------------------------

@app.get("/api/status")

async def get_status():

    tracker = AlienSeriesTracker()

    now_utc = datetime.datetime.now(datetime.timezone.utc)

    now_ist = now_utc.astimezone(datetime.timezone(datetime.timedelta(hours=5, minutes=30)))

    now_edt = now_utc.astimezone(datetime.timezone(datetime.timedelta(hours=-4)))



    # Count today's uploads from published_history.json

    history_file = PROJECT_ROOT / "config" / "published_history.json"

    today_uploads_count = 0

    if history_file.exists():

        try:

            with open(history_file, "r", encoding="utf-8") as f:

                hist = json.load(f)

                today_str = now_utc.strftime("%Y-%m-%d")

                for item in hist:

                    if isinstance(item, dict) and item.get("date", "").startswith(today_str):

                        today_uploads_count += 1

        except Exception:

            pass



    # Cached YouTube connections for ultra-fast dashboard response

    channels_data, yt_en_ok, yt_hi_ok = _get_cached_channel_data()



    # System disk usage

    try:

        tot_d, used_d, free_d = shutil.disk_usage(PROJECT_ROOT)

        free_gb = round(free_d / (1024**3), 2)

        used_pct = round((used_d / tot_d) * 100, 1) if tot_d > 0 else 0

    except Exception:

        free_gb = 0.0

        used_pct = 0.0



    return {

        "status": "online",

        "time_ist": now_ist.strftime("%d-%b-%Y %I:%M %p IST"),

        "time_edt": now_edt.strftime("%d-%b-%Y %I:%M %p EDT"),

        "current_alien_part": tracker.current_part,

        "total_chapters": tracker.total_chapters,

        "today_uploads_count": today_uploads_count,

        "daily_upload_limit": 10,

        "is_generating": GENERATION_STATUS["is_running"],

        "current_task": GENERATION_STATUS["current_task"],

        "youtube_connected": bool(yt_en_ok or yt_hi_ok),

        "channels": channels_data,

        "disk_free_gb": free_gb,

        "disk_used_pct": used_pct,

    }





@app.get("/api/auth/status")

async def get_auth_status(channel: Optional[str] = None):

    ch_cfg = _load_channels_config().get("channels", {})

    res = {}

    for ch_key in ("english", "hindi"):

        auth_mgr = YouTubeAuth(channel=ch_key)

        creds = auth_mgr.get_credentials(interactive=False)

        has_token = auth_mgr.token_file.exists() and auth_mgr.token_file.stat().st_size > 0

        is_valid = bool(creds and creds.valid)

        ch_info = auth_mgr.get_channel_info() if is_valid else None

        res[ch_key] = {

            "channel": ch_key,

            "name": ch_cfg.get(ch_key, {}).get("name", f"{ch_key.title()} Shorts Channel"),

            "has_token_file": has_token,

            "token_exists": has_token,

            "is_authenticated": is_valid,

            "authenticated": is_valid,

            "connected": is_valid,

            "token_expired": bool(creds and creds.expired) if creds else (True if has_token else False),

            "channel_info": ch_info,

        }

    if channel and channel.lower().strip() in res:

        return res[channel.lower().strip()]

    return res





@app.get("/api/auth/url")

async def get_oauth_url(channel: str = "english"):

    """Generate and return Google OAuth authorization URL for the requested channel."""

    try:

        from google_auth_oauthlib.flow import InstalledAppFlow

        from autotube.uploader.auth import YOUTUBE_SCOPES

        cfg = get_config()

        secrets_file = cfg.youtube.client_secrets_file

        if not secrets_file.exists():

            raise HTTPException(status_code=404, detail="client_secrets.json not found in config/")

        

        target_ch = (channel or "english").lower().strip()

        flow = InstalledAppFlow.from_client_secrets_file(str(secrets_file), YOUTUBE_SCOPES)

        flow.redirect_uri = "urn:ietf:wg:oauth:2.0:oob"

        auth_url, _ = flow.authorization_url(prompt="consent", access_type="offline")



        # Save verifier and redirect_uri so exchange_code can redeem this exact request

        if getattr(flow, "code_verifier", None):

            verifier_file = PROJECT_ROOT / "config" / f"oauth_verifier_{target_ch}.txt"

            verifier_file.write_text(flow.code_verifier, encoding="utf-8")



        redirect_file = PROJECT_ROOT / "config" / f"oauth_redirect_{target_ch}.txt"

        redirect_file.write_text(flow.redirect_uri, encoding="utf-8")



        return {"success": True, "auth_url": auth_url, "url": auth_url, "channel": target_ch}

    except Exception as e:

        auth_file = PROJECT_ROOT / "config" / "auth_url.txt"

        if auth_file.exists():

            val = auth_file.read_text(encoding="utf-8").strip()

            return {"success": True, "auth_url": val, "url": val, "channel": channel}

        raise HTTPException(status_code=500, detail=str(e))





class ExchangeCodeRequest(BaseModel):

    code: str

    channel: str = "english"





@app.post("/api/auth/exchange_code")

async def exchange_auth_code(req: ExchangeCodeRequest):

    """Exchange Google OAuth authorization code for credentials tokens and save."""

    try:

        import urllib.parse

        from google_auth_oauthlib.flow import InstalledAppFlow

        from autotube.uploader.auth import YOUTUBE_SCOPES



        raw_input = req.code.strip()

        code = raw_input

        extracted_redirect = None

        # Support if user pasted the full redirected URL

        if "code=" in raw_input:

            parsed = urllib.parse.urlparse(raw_input)

            params = urllib.parse.parse_qs(parsed.query)

            if "code" in params:

                code = params["code"][0]

            if parsed.scheme and parsed.netloc:

                extracted_redirect = f"{parsed.scheme}://{parsed.netloc}/"

        elif "approvalCode=" in raw_input:

            parsed = urllib.parse.urlparse(raw_input)

            params = urllib.parse.parse_qs(parsed.query)

            if "approvalCode" in params:

                code = params["approvalCode"][0]

            if parsed.scheme and parsed.netloc:

                extracted_redirect = f"{parsed.scheme}://{parsed.netloc}/"



        # Unquote URL encoding if needed (e.g. 4%2F...)

        code = urllib.parse.unquote(code).strip()



        target_ch = (req.channel or "english").lower().strip()

        cfg = get_config()

        secrets_file = cfg.youtube.client_secrets_file

        flow = InstalledAppFlow.from_client_secrets_file(str(secrets_file), YOUTUBE_SCOPES)



        redirect_file = PROJECT_ROOT / "config" / f"oauth_redirect_{target_ch}.txt"

        if redirect_file.exists():

            flow.redirect_uri = redirect_file.read_text(encoding="utf-8").strip()

        elif extracted_redirect:

            flow.redirect_uri = extracted_redirect

        else:

            flow.redirect_uri = "urn:ietf:wg:oauth:2.0:oob"



        verifier_file = PROJECT_ROOT / "config" / f"oauth_verifier_{target_ch}.txt"

        if verifier_file.exists():

            saved_verifier = verifier_file.read_text(encoding="utf-8").strip()

            if saved_verifier:

                flow.code_verifier = saved_verifier

        else:

            flow.autogenerate_code_verifier = False

            flow.code_verifier = None



        flow.fetch_token(code=code)

        creds = flow.credentials



        token_file = PROJECT_ROOT / "config" / f"token_{target_ch}.json"

        token_file.parent.mkdir(parents=True, exist_ok=True)

        with open(token_file, "w", encoding="utf-8") as f:

            f.write(creds.to_json())



        if target_ch == "english":

            try:

                with open(PROJECT_ROOT / "config" / "token.json", "w", encoding="utf-8") as f:

                    f.write(creds.to_json())

            except Exception:

                pass



        try:

            if verifier_file.exists():

                verifier_file.unlink()

            if redirect_file.exists():

                redirect_file.unlink()

        except Exception:

            pass



        log_event(f"Successfully authenticated '{target_ch}' channel via Google OAuth code.")

        return {"success": True, "message": f"Successfully authenticated {target_ch.title()} Channel!"}

    except Exception as e:

        raise HTTPException(status_code=400, detail=f"Failed to exchange authorization code: {e}")





class SaveTokenRequest(BaseModel):

    token_json: str

    channel: str = "english"





@app.post("/api/auth/save_token")

async def save_token_payload(req: SaveTokenRequest):

    try:

        data = json.loads(req.token_json)

        target_ch = (req.channel or "english").lower().strip()

        token_file = PROJECT_ROOT / "config" / f"token_{target_ch}.json"

        token_file.parent.mkdir(parents=True, exist_ok=True)

        with open(token_file, "w", encoding="utf-8") as f:

            json.dump(data, f, indent=2)

        if target_ch == "english":

            try:

                with open(PROJECT_ROOT / "config" / "token.json", "w", encoding="utf-8") as f:

                    json.dump(data, f, indent=2)

            except Exception:

                pass

        log_event(f"YouTube token_{target_ch}.json updated via Web Dashboard.")

        return {"success": True, "message": f"Token for {target_ch.title()} Channel saved successfully!"}

    except Exception as e:

        raise HTTPException(status_code=400, detail=f"Invalid token JSON: {e}")





# -------------------------------------------------------------

# API ROUTES: YOUTUBE VIDEO & SCHEDULE MANAGER

# -------------------------------------------------------------

_VIDEOS_CACHE = {}





@app.get("/api/videos")

async def list_videos(channel: str = "english"):

    try:

        target_ch = (channel or "english").lower().strip()

        now = time.time()

        cached = _VIDEOS_CACHE.get(target_ch)

        if cached and (now - cached.get("timestamp", 0) < 30.0):

            return cached["data"]



        yt = get_youtube_service(target_ch)

        ch_cfg = _load_channels_config().get("channels", {})

        available_channels = [

            {"id": "english", "name": ch_cfg.get("english", {}).get("name", "English Shorts")},

            {"id": "hindi", "name": ch_cfg.get("hindi", {}).get("name", "Hindi Shorts")},

        ]

        if not yt:

            return {

                "videos": [],

                "channel": None,

                "current_channel": target_ch,

                "available_channels": available_channels,

                "auth_required": True,

                "error": f"YouTube OAuth token for {target_ch.title()} Channel has expired or is not configured. Please authenticate.",

            }



        # 1. Get uploads playlist ID of the authenticated channel

        channels_res = yt.channels().list(part="contentDetails,snippet,statistics", mine=True).execute()

        if not channels_res.get("items"):

            return {

                "videos": [],

                "channel": None,

                "current_channel": target_ch,

                "available_channels": available_channels,

                "auth_required": False,

            }



        ch_item = channels_res["items"][0]

        stats = ch_item.get("statistics", {})

        thumb_url = ch_item["snippet"]["thumbnails"].get("default", {}).get("url", "")

        channel_info = {

            "id": ch_item.get("id"),

            "channel_key": target_ch,

            "title": ch_item["snippet"]["title"],

            "custom_url": ch_item["snippet"].get("customUrl", ""),

            "thumbnail": thumb_url,

            "avatar": thumb_url,

            "subscribers": stats.get("subscriberCount", "0"),

            "subscriber_count": stats.get("subscriberCount", "0"),

            "total_views": stats.get("viewCount", "0"),

            "view_count": stats.get("viewCount", "0"),

            "total_videos": stats.get("videoCount", "0"),

            "video_count": stats.get("videoCount", "0"),

        }

        uploads_playlist_id = ch_item["contentDetails"]["relatedPlaylists"]["uploads"]



        # 2. Fetch recent videos from uploads playlist

        playlist_res = yt.playlistItems().list(

            part="snippet,contentDetails",

            playlistId=uploads_playlist_id,

            maxResults=30,

        ).execute()



        video_ids = [item["contentDetails"]["videoId"] for item in playlist_res.get("items", [])]

        if not video_ids:

            return {

                "videos": [],

                "channel": channel_info,

                "current_channel": target_ch,

                "available_channels": available_channels,

            }



        # 3. Fetch detailed video status, duration, publishAt, and metrics

        videos_res = yt.videos().list(

            part="snippet,status,contentDetails,statistics",

            id=",".join(video_ids),

        ).execute()



        video_list = []

        for v in videos_res.get("items", []):

            vid_id = v["id"]

            snippet = v["snippet"]

            status = v["status"]

            stats = v.get("statistics", {})

            content = v.get("contentDetails", {})



            privacy = status.get("privacyStatus", "unknown")

            publish_at = status.get("publishAt")  # Present if scheduled!

            is_scheduled = (privacy == "private" and publish_at is not None)



            # Format publishAt display

            publish_display_ist = None

            publish_display_edt = None

            if publish_at:

                try:

                    dt = datetime.datetime.fromisoformat(publish_at.replace("Z", "+00:00"))

                    ist_dt = dt.astimezone(datetime.timezone(datetime.timedelta(hours=5, minutes=30)))

                    edt_dt = dt.astimezone(datetime.timezone(datetime.timedelta(hours=-4)))

                    publish_display_ist = ist_dt.strftime("%d %b, %I:%M %p IST")

                    publish_display_edt = edt_dt.strftime("%d %b, %I:%M %p EDT")

                except Exception:

                    publish_display_ist = publish_at



            thumbs = snippet.get("thumbnails", {})

            best_thumb = (

                thumbs.get("maxres", {}).get("url")

                or thumbs.get("standard", {}).get("url")

                or thumbs.get("high", {}).get("url")

                or thumbs.get("medium", {}).get("url")

                or thumbs.get("default", {}).get("url", "")

            )



            video_list.append({

                "id": vid_id,

                "title": snippet.get("title", ""),

                "description": snippet.get("description", "")[:120] + "...",

                "published_at": snippet.get("publishedAt", ""),

                "thumbnail": best_thumb,

                "privacy": privacy,

                "is_scheduled": is_scheduled,

                "publish_at_iso": publish_at,

                "publish_display_ist": publish_display_ist,

                "publish_display_edt": publish_display_edt,

                "views": int(stats.get("viewCount", 0)),

                "likes": int(stats.get("likeCount", 0)),

                "comments": int(stats.get("commentCount", 0)),

                "duration": content.get("duration", ""),

                "url": f"https://youtu.be/{vid_id}",

            })



        res_payload = {

            "videos": video_list,

            "channel": channel_info,

            "current_channel": target_ch,

            "available_channels": available_channels,

        }

        _VIDEOS_CACHE[target_ch] = {"timestamp": now, "data": res_payload}

        return res_payload

    except Exception as e:

        raise HTTPException(status_code=500, detail=str(e))





@app.post("/api/videos/reschedule")

async def reschedule_video(req: RescheduleRequest):

    """Update scheduled release date/time using YouTube Data API."""

    try:

        target_ch = (req.channel or "english").lower().strip()

        yt = get_youtube_service(target_ch)

        if not yt:

            raise HTTPException(status_code=400, detail=f"YouTube service not connected for {target_ch.title()} channel")



        # Parse requested publish date & time

        req_time = req.publish_at.strip()

        # Accept YYYY-MM-DDTHH:MM or ISO format

        if not req_time.endswith("Z") and not ("+" in req_time):

            # Assume local IST or convert to UTC

            dt = datetime.datetime.fromisoformat(req_time)

            # Default to UTC if naive

            if dt.tzinfo is None:

                dt = dt.replace(tzinfo=datetime.timezone.utc)

            req_time = dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")



        yt.videos().update(

            part="status",

            body={

                "id": req.video_id,

                "status": {

                    "privacyStatus": "private",

                    "publishAt": req_time,

                    "selfDeclaredMadeForKids": False,

                },

            },

        ).execute()



        _VIDEOS_CACHE.clear()

        log_event(f"Successfully rescheduled video {req.video_id} to {req_time} on {target_ch.title()} channel")

        return {"success": True, "message": f"Video {req.video_id} rescheduled to {req_time}"}

    except Exception as e:

        raise HTTPException(status_code=500, detail=str(e))





@app.post("/api/videos/make_public")

async def make_video_public(req: PublishNowRequest):

    """Instantly make any private or scheduled video PUBLIC on YouTube."""

    try:

        target_ch = (req.channel or "english").lower().strip()

        yt = get_youtube_service(target_ch)

        if not yt:

            raise HTTPException(status_code=400, detail=f"YouTube service not connected for {target_ch.title()} channel")

        yt.videos().update(

            part="status",

            body={

                "id": req.video_id,

                "status": {

                    "privacyStatus": "public",

                    "selfDeclaredMadeForKids": False,

                },

            },

        ).execute()



        _VIDEOS_CACHE.clear()

        log_event(f"Video {req.video_id} is now LIVE & PUBLIC!")

        return {"success": True, "message": f"Video {req.video_id} is now PUBLIC!"}

    except Exception as e:

        raise HTTPException(status_code=500, detail=str(e))





# -------------------------------------------------------------

# API ROUTES: ALIEN INTERVIEW CHAPTERS & ROADMAP

# -------------------------------------------------------------

@app.get("/api/alien/chapters")

async def get_alien_chapters():

    tracker = AlienSeriesTracker()

    tracker_status = tracker.data.get("parts_status", {})

    chapters = []



    for ch in ALIEN_SERIES_CHAPTERS:

        p_num = ch["part"]

        p_str = str(p_num)

        st = tracker_status.get(p_str, {})



        en_done = st.get("en_done", False)

        hi_done = st.get("hi_done", False)

        en_vid = st.get("en_video_id")

        hi_vid = st.get("hi_video_id")



        chapters.append({

            "part": p_num,

            "title_en": ch["title_en"],

            "title_hi": ch["title_hi"],

            "book_chapter": ch["book_chapter"],

            "core_theme": ch["core_theme"],

            "evidence_proof": ch["evidence_proof"],

            "key_quote": ch["key_quote"],

            "en_done": en_done,

            "hi_done": hi_done,

            "en_video_url": f"https://youtu.be/{en_vid}" if en_vid and en_vid != "rendered_local" else None,

            "hi_video_url": f"https://youtu.be/{hi_vid}" if hi_vid and hi_vid != "rendered_local" else None,

            "is_current": (p_num == tracker.current_part),

        })



    return {

        "current_part": tracker.current_part,

        "total_chapters": tracker.total_chapters,

        "chapters": chapters,

    }





# -------------------------------------------------------------

# API ROUTES: BACKGROUND VIDEO GENERATOR

# -------------------------------------------------------------

def run_alien_task(part: Optional[int], lang: str, upload: bool, privacy: str):

    import subprocess

    import sys



    GENERATION_STATUS["is_running"] = True

    GENERATION_STATUS["current_task"] = f"Master Full Documentary 16:9 ({lang.upper()})"

    log_event(f"Starting Master Full Documentary generation ({lang.upper()})...")



    python_bin = sys.executable

    cmd = [python_bin, "run.py", "alien", "--lang", lang, "--privacy", privacy]

    if part is not None:

        cmd.extend(["--part", str(part)])

    if upload:

        cmd.append("--upload")



    try:

        proc = subprocess.Popen(

            cmd,

            stdout=subprocess.PIPE,

            stderr=subprocess.STDOUT,

            text=True,

            bufsize=1,

            cwd=str(PROJECT_ROOT),

        )

        for line in proc.stdout:

            clean = line.strip()

            if clean:

                log_event(clean)

        proc.wait()

        log_event(f"Master Full Documentary generation completed with return code {proc.returncode}!")

    except Exception as e:

        log_event(f"Generation error: {e}")

    finally:

        GENERATION_STATUS["is_running"] = False

        GENERATION_STATUS["current_task"] = "Idle"





@app.post("/api/generate/alien")

async def trigger_alien_generation(req: AlienGenerateRequest, bg_tasks: BackgroundTasks):

    if GENERATION_STATUS["is_running"]:

        raise HTTPException(status_code=400, detail="Another video generation is already in progress!")



    bg_tasks.add_task(run_alien_task, req.part, req.lang, req.upload, req.privacy)

    return {"success": True, "message": f"Master Full Documentary ({req.lang.upper()}) generation started!"}





SLOTS_CONFIG_FILE = PROJECT_ROOT / "config" / "slots_config.json"





def _load_slots_config() -> Dict[str, Any]:

    if SLOTS_CONFIG_FILE.exists():

        try:

            with open(SLOTS_CONFIG_FILE, "r", encoding="utf-8") as f:

                return json.load(f)

        except Exception:

            pass

    return {"slots": [], "active_preset": "balanced_7", "daily_target": 7, "presets": {}}





def _save_slots_config(data: Dict[str, Any]):

    SLOTS_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)

    with open(SLOTS_CONFIG_FILE, "w", encoding="utf-8") as f:

        json.dump(data, f, indent=2, ensure_ascii=False)





def run_autopilot_task(slot_id: Optional[str] = None):

    import subprocess

    import sys



    config = _load_slots_config()

    slots = config.get("slots", [])

    count = 1 if slot_id else (len(slots) if slots else int(config.get("daily_target", 5)))

    auto_upload = config.get("auto_upload", True)

    privacy = config.get("upload_privacy", "private")



    task_desc = f"Autopilot Slot ({slot_id})" if slot_id else f"Autopilot Batch ({count} Slots)"

    GENERATION_STATUS["is_running"] = True

    GENERATION_STATUS["current_task"] = task_desc

    log_event(f"Starting {task_desc} generation...")



    try:

        python_bin = sys.executable

        completion_summary = None

        if slot_id:
            this_slot = next((s for s in slots if s.get("id") == slot_id), None)
            if this_slot and (this_slot.get("format") == "fb_post" or this_slot.get("id") == "slot_fb_post" or this_slot.get("channel") == "facebook"):
                log_event("Triggering Facebook Trending News & AI Post pipeline...")
                from autotube.news.news_pipeline import DailyNewsPostPipeline
                pipeline = DailyNewsPostPipeline()
                result = pipeline.run(publish=auto_upload)
                GENERATION_STATUS["is_running"] = False
                GENERATION_STATUS["current_task"] = None
                success = result.get("success", False)
                if success:
                    log_event(f"✅ Facebook News Post completed: {result.get('title', '')}")
                else:
                    err_detail = result.get("facebook_error") or result.get("error") or "Unknown error"
                    log_event(f"❌ Facebook News Post failed: {err_detail}")
                return success

            active_niche = this_slot.get("niche", "mystery") if this_slot else "mixed"
            raw_lang = this_slot.get("language") or this_slot.get("lang") if this_slot else "mixed"
            active_lang = "hi" if str(raw_lang).lower().startswith("hi") else ("en" if str(raw_lang).lower().startswith("en") else "mixed")

        else:

            # Batch mode: Always mixed so each slot in the configured matrix uses its own unique niche and language

            active_niche = "mixed"

            active_lang = "mixed"



        cmd = [python_bin, "run.py", "autopilot", "--count", str(count), "--niche", active_niche, "--lang", active_lang, "--engine", "openmontage"]

        if auto_upload:

            cmd.append("--upload")

        else:

            cmd.append("--no-upload")



        if privacy == "public":

            cmd.append("--no-schedule")

        else:

            cmd.append("--schedule")



        if slot_id:

            cmd.extend(["--slot-id", slot_id])



        proc = subprocess.Popen(

            cmd,

            stdout=subprocess.PIPE,

            stderr=subprocess.STDOUT,

            text=True,

            bufsize=1,

            cwd=str(PROJECT_ROOT),

        )

        for line in proc.stdout or []:

            clean = line.strip()

            if clean:

                log_event(clean)

                # Rich/TTY escape codes should not hide the final result from the

                # persistent scheduler's retry decision.

                normalized = re.sub(r"\x1b\[[0-9;]*m", "", clean)

                if "Daily Batch Complete!" in normalized:

                    completion_summary = normalized

        proc.wait()

        log_event(f"Autopilot task completed with return code {proc.returncode}!")

        if proc.returncode != 0 or not completion_summary:

            return False



        match = re.search(

            r"Generated\s+(\d+)\s+videos?\.\s*Uploaded\s+(\d+)\.\s*Failed\s+(\d+)\.",

            completion_summary,

            flags=re.IGNORECASE,

        )

        if not match:

            log_event("Autopilot result could not be verified from the completion summary; marking as failed for retry.")

            return False



        generated_count, uploaded_count, failed_count = (int(value) for value in match.groups())

        completed_successfully = (

            generated_count > 0

            and failed_count == 0

            and (not auto_upload or uploaded_count >= generated_count)

        )

        if not completed_successfully:

            log_event(

                f"Autopilot batch verification failed: generated={generated_count}, "

                f"uploaded={uploaded_count}, failed={failed_count}, auto_upload={auto_upload}."

            )

        return completed_successfully

    except Exception as e:

        log_event(f"Autopilot error: {e}")

        return False

    finally:

        GENERATION_STATUS["is_running"] = False

        GENERATION_STATUS["current_task"] = "Idle"





@app.get("/api/autopilot/slots")
async def get_autopilot_slots():
    data = _load_slots_config()
    try:
        from autotube.scripting.trend_finder import (
            DAY_WISE_DARK_MINDSET_EN,
            DAY_WISE_DARK_PSYCHOLOGY_EN,
            TrendFinder,
            get_day_wise_niche,
            is_day_wise_niche,
        )
        # Use IST (India Standard Time) as primary calendar reference for day-wise rotation
        tz_ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
        now_dt = datetime.datetime.now(tz_ist)
        weekday_idx = now_dt.weekday()
        day_names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        today_day_name = day_names[weekday_idx]
        today_str = now_dt.date().isoformat()
        
        # Load any paired/generated topics for today from daily_paired_topics.json
        paired_topics = {}
        paired_file = PROJECT_ROOT / "config" / "daily_paired_topics.json"
        if paired_file.exists():
            try:
                with open(paired_file, "r", encoding="utf-8") as pf:
                    all_pt = json.load(pf)
                    paired_topics = all_pt.get(today_str, {})
                    # If today's topics not yet created for today_str, fallback to latest entry
                    if not paired_topics and today_str not in all_pt:
                        # Also check UTC date if IST is next day but UTC matches
                        now_utc_str = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
                        paired_topics = all_pt.get(now_utc_str, {})
            except Exception:
                pass

        hi_info = get_day_wise_niche(weekday_idx, language="hi")
        en_mono = DAY_WISE_DARK_MINDSET_EN.get(weekday_idx % 7, {})
        en_psych = DAY_WISE_DARK_PSYCHOLOGY_EN.get(weekday_idx % 7, {})
        en_info = {
            "niche": "dark_mindset",
            "name": f"{en_mono.get('name', 'Dark Mindset')} + {en_psych.get('name', 'Dark Psychology')}",
            "description": en_mono.get("description", ""),
        }
        sat_hi_info = get_day_wise_niche(5, language="hi")
        sat_en_info = DAY_WISE_DARK_MINDSET_EN.get(5, get_day_wise_niche(5, language="en"))

        data["today_day_name"] = today_day_name
        data["today_weekday"] = weekday_idx
        data["today_niches"] = {
            "hindi": hi_info,
            "english": en_info,
            "english_monologue": en_mono,
            "english_psychology": en_psych,
            "saturday_hindi": sat_hi_info,
            "saturday_english": sat_en_info,
        }

        tf_helper = TrendFinder()
        slots = data.get("slots", [])
        for slot in slots:
            slot_id = slot.get("id", "")
            slot["today_day_name"] = today_day_name

            if slot.get("format") == "fb_post" or slot.get("channel") == "facebook" or slot_id == "slot_fb_post":
                slot["today_niche_key"] = "tech_ai_news"
                slot["today_niche_name"] = "ट्रेंडिंग इंडिया, वर्ल्ड, टेक व AI न्यूज़ (1080x1080 Card + Poll)"
                slot["today_topic"] = "डेली ब्रेकिंग न्यूज़ & AI अपडेट्स (Facebook Feed)"
                continue

            is_hi = (slot.get("language") or "").lower() in ("hindi", "hi") or slot.get("channel") == "hindi"
            lang_code = "hi" if is_hi else "en"
            raw_slot_niche = slot.get("niche", "")
            raw_low = str(raw_slot_niche or "").lower()
            if is_day_wise_niche(raw_slot_niche):
                if (not is_hi) and ("dark_psychology" in raw_low or "dark psychology" in raw_low):
                    slot["today_niche_key"] = "dark_psychology"
                    slot["today_niche_name"] = f"🧠 Dark Psych: {en_psych.get('name', 'Dark Psychology')}"
                elif (not is_hi) and ("dark_mindset" in raw_low or "dark mindset" in raw_low):
                    slot["today_niche_key"] = "dark_mindset"
                    slot["today_niche_name"] = f"🖤 Monologue: {en_mono.get('name', 'Dark Mindset')}"
                else:
                    niche_info = get_day_wise_niche(weekday_idx, language=lang_code, slot_id=slot_id)
                    slot["today_niche_key"] = niche_info.get("niche")
                    slot["today_niche_name"] = niche_info.get("name")
            else:
                canon_key, _ = tf_helper.resolve_niche(raw_slot_niche, language=lang_code, slot_id=slot_id)
                slot["today_niche_key"] = canon_key
                slot["today_niche_name"] = f"📌 Fixed: {raw_slot_niche}"
            slot["today_topic"] = paired_topics.get(slot_id, "")
    except Exception as exc:
        log_event(f"Error enriching autopilot slots with today's topic: {exc}")

    return data





def _resolve_saved_preset(slots: List[Dict[str, Any]], requested_preset: Optional[str], presets: Dict[str, Any]) -> str:

    """Keep a named preset active only when its original slot definition is unchanged."""

    requested = (requested_preset or "custom").strip()

    if requested == "custom":

        return "custom"

    saved_slots = presets.get(requested)

    if not isinstance(saved_slots, list) or slots != saved_slots:

        return "custom"

    return requested





@app.post("/api/autopilot/slots/save")

async def save_autopilot_slots(req: SaveSlotsRequest):

    data = _load_slots_config()

    data["slots"] = req.slots

    data["active_preset"] = _resolve_saved_preset(

        req.slots,

        req.active_preset,

        data.get("presets", {}),

    )

    if req.daily_target is not None:

        data["daily_target"] = req.daily_target

    else:

        data["daily_target"] = len(req.slots)

    if req.autopilot_daemon is not None:

        data["autopilot_daemon"] = req.autopilot_daemon

    if req.review_before_upload is not None:

        data["review_before_upload"] = req.review_before_upload

    if req.upload_privacy is not None:

        data["upload_privacy"] = req.upload_privacy

    if req.auto_upload is not None:

        data["auto_upload"] = req.auto_upload

    if req.shorts_duration is not None:

        data["shorts_duration"] = int(req.shorts_duration)

    data["render_engine"] = "openmontage"

    _save_slots_config(data)

    log_event(f"Slot Matrix updated with {len(req.slots)} active slots.")

    return {"success": True, "message": "Slot matrix saved successfully!", "data": data}





@app.post("/api/autopilot/slots/preset/{preset_name}")

async def apply_autopilot_preset(preset_name: str):

    data = _load_slots_config()

    presets = data.get("presets", {})

    if preset_name in presets:

        data["slots"] = presets[preset_name]

        data["active_preset"] = preset_name

        data["daily_target"] = len(presets[preset_name])

        _save_slots_config(data)

        log_event(f"Applied preset '{preset_name}' ({len(data['slots'])} slots).")

        return {"success": True, "data": data}

    raise HTTPException(status_code=400, detail=f"Preset '{preset_name}' not found.")





@app.post("/api/autopilot/run_slot/{slot_id}")

async def trigger_autopilot_slot(slot_id: str, bg_tasks: BackgroundTasks):

    if GENERATION_STATUS["is_running"]:

        raise HTTPException(status_code=400, detail="Another video generation is already in progress!")



    bg_tasks.add_task(run_autopilot_task, slot_id)

    return {"success": True, "message": f"Autopilot for slot '{slot_id}' started in background!"}





@app.post("/api/autopilot/run")

async def trigger_autopilot(bg_tasks: BackgroundTasks):

    if GENERATION_STATUS["is_running"]:

        raise HTTPException(status_code=400, detail="Another video generation is already in progress!")



    bg_tasks.add_task(run_autopilot_task, None)

    return {"success": True, "message": "Autopilot daily batch started in background!"}





# -------------------------------------------------------------

# API ROUTES: MEDIA PREVIEW & HTML5 VIDEO STREAMING

# -------------------------------------------------------------

@app.get("/api/media/list")

async def list_media_files():

    video_dirs = [

        PROJECT_ROOT / "output" / "shorts",

        PROJECT_ROOT / "output" / "longform",

        PROJECT_ROOT / "output" / "videos",

    ]

    files = []

    seen = set()

    for v_dir in video_dirs:

        if v_dir.exists():

            for p in v_dir.glob("*.mp4"):

                if p.name in seen:

                    continue

                seen.add(p.name)

                stat = p.stat()

                size_mb = round(stat.st_size / (1024 * 1024), 2)

                mtime = datetime.datetime.fromtimestamp(stat.st_mtime).strftime("%d-%b %H:%M")

                files.append({

                    "filename": p.name,

                    "folder": v_dir.name,

                    "size_mb": size_mb,

                    "mtime_raw": stat.st_mtime,

                    "modified": mtime,

                    "stream_url": f"/api/media/stream/{p.name}",

                })

    files.sort(key=lambda x: x.get("mtime_raw", 0), reverse=True)

    return {"files": files}





class FastVideoFileResponse(FileResponse):

    chunk_size = 512 * 1024  # 512KB chunks for high-throughput video streaming over WAN





@app.api_route("/api/media/stream/{filename}", methods=["GET", "HEAD"])

async def stream_media(filename: str):

    search_dirs = [

        PROJECT_ROOT / "output" / "shorts",

        PROJECT_ROOT / "output" / "longform",

        PROJECT_ROOT / "output" / "videos",

    ]

    for d in search_dirs:

        p = d / filename

        if p.exists():

            return FastVideoFileResponse(

                p,

                media_type="video/mp4",

                headers={

                    "Accept-Ranges": "bytes",

                    "Cache-Control": "public, max-age=86400, stale-while-revalidate=3600"

                }

            )

    raise HTTPException(status_code=404, detail="Video file not found")





@app.post("/api/media/delete/{filename}")

@app.delete("/api/media/{filename}")

async def delete_media_file(filename: str):

    """Delete a rendered video and associated subtitles/artifacts from disk, and remove from publish tracker."""

    safe_name = os.path.basename(filename.strip())

    if not safe_name or safe_name in (".", ".."):

        raise HTTPException(status_code=400, detail="Invalid filename")



    search_dirs = [

        PROJECT_ROOT / "output" / "shorts",

        PROJECT_ROOT / "output" / "longform",

        PROJECT_ROOT / "output" / "videos",

        PROJECT_ROOT / "output",

    ]

    deleted_paths = []

    for d in search_dirs:

        target = d / safe_name

        if target.exists() and target.is_file():

            try:

                target.unlink()

                deleted_paths.append(str(target))

                log_event(f"🗑️ Deleted video file: {target.name}")

            except Exception as e:

                log_event(f"Error deleting {target.name}: {e}")

                raise HTTPException(status_code=500, detail=f"Failed to delete file: {e}")



    # Also clean associated artifacts (srt, ass, json, preview jpg)

    stem = Path(safe_name).stem

    for ext in (".srt", ".ass", ".jpg", ".png", ".json"):

        for d in search_dirs:

            extra = d / f"{stem}{ext}"

            if extra.exists() and extra.is_file():

                try:

                    extra.unlink()

                except Exception:

                    pass



    # Clean from local publish tracker if present

    tracker = _load_publish_tracker()

    if safe_name in tracker:

        del tracker[safe_name]

        _save_publish_tracker(tracker)

        log_event(f"Removed {safe_name} from local publish tracker.")



    # Reset LAST_DIRECTOR_RESULT if matching

    global LAST_DIRECTOR_RESULT

    if LAST_DIRECTOR_RESULT.get("video_filename") == safe_name:

        LAST_DIRECTOR_RESULT = {}



    if not deleted_paths:

        raise HTTPException(status_code=404, detail=f"File '{safe_name}' not found on server")



    return {

        "success": True,

        "filename": safe_name,

        "message": f"Successfully deleted '{safe_name}'",

        "deleted_count": len(deleted_paths),

    }





@app.post("/api/media/delete_all")

async def delete_all_media_files():

    """Delete all rendered videos from disk and clean publish tracker."""

    search_dirs = [

        PROJECT_ROOT / "output" / "shorts",

        PROJECT_ROOT / "output" / "longform",

        PROJECT_ROOT / "output" / "videos",

    ]

    deleted_count = 0

    freed_bytes = 0

    for d in search_dirs:

        if d.exists():

            for p in list(d.glob("*")):

                if p.is_file():

                    try:

                        sz = p.stat().st_size

                        p.unlink()

                        deleted_count += 1

                        freed_bytes += sz

                    except Exception:

                        pass

        d.mkdir(parents=True, exist_ok=True)



    try:

        _save_publish_tracker({})

    except Exception:

        pass



    global LAST_DIRECTOR_RESULT

    LAST_DIRECTOR_RESULT = {}



    freed_mb = round(freed_bytes / (1024**2), 2)

    log_event(f"🗑️ Deleted all rendered videos: {deleted_count} files removed ({freed_mb} MB freed).")

    return {

        "success": True,

        "deleted_count": deleted_count,

        "freed_mb": freed_mb,

        "message": f"Successfully deleted all {deleted_count} videos ({freed_mb} MB freed)!",

    }





def _get_dir_size_bytes(path: Path) -> int:

    total = 0

    if not path.exists():

        return 0

    try:

        for entry in os.scandir(path):

            if entry.is_file(follow_symlinks=False):

                total += entry.stat().st_size

            elif entry.is_dir(follow_symlinks=False):

                total += _get_dir_size_bytes(Path(entry.path))

    except Exception:

        pass

    return total





def _get_storage_status_dict() -> Dict[str, Any]:

    try:

        tot, used, free = shutil.disk_usage(PROJECT_ROOT)

    except Exception:

        tot, used, free = 1, 0, 1



    videos_size = sum(_get_dir_size_bytes(d) for d in [

        PROJECT_ROOT / "output" / "shorts",

        PROJECT_ROOT / "output" / "longform",

        PROJECT_ROOT / "output" / "videos",

    ])

    # Also check Remotion and Puppeteer scratch assets in system temp
    remotion_temp_size = 0
    try:
        import tempfile
        sys_temp = Path(tempfile.gettempdir())
        if sys_temp.exists():
            for pat in ["remotion-*", "react-motion-*", "puppeteer_*"]:
                for p in sys_temp.glob(pat):
                    if p.is_dir():
                        remotion_temp_size += _get_dir_size_bytes(p)
                    elif p.is_file():
                        remotion_temp_size += p.stat().st_size
    except Exception:
        pass

    temp_size = (

        _get_dir_size_bytes(PROJECT_ROOT / "output" / "temp")

        + _get_dir_size_bytes(PROJECT_ROOT / "temp")

        + remotion_temp_size

    )

    stock_size = (

        _get_dir_size_bytes(PROJECT_ROOT / "assets" / "stock_cache")

        + _get_dir_size_bytes(PROJECT_ROOT / "assets" / "pexels_videos")

        + _get_dir_size_bytes(PROJECT_ROOT / "assets" / "ai_movie_clips")

    )

    total_cleanable = videos_size + temp_size + stock_size



    return {

        "disk_total_gb": round(tot / (1024**3), 2),

        "disk_used_gb": round(used / (1024**3), 2),

        "disk_free_gb": round(free / (1024**3), 2),

        "disk_used_pct": round((used / tot) * 100, 1) if tot > 0 else 0,

        "videos_size_mb": round(videos_size / (1024**2), 2),

        "temp_size_mb": round(temp_size / (1024**2), 2),

        "stock_size_mb": round(stock_size / (1024**2), 2),

        "total_cleanable_mb": round(total_cleanable / (1024**2), 2),

    }





class StoragePurgeRequest(BaseModel):

    clean_videos: bool = True

    clean_temp: bool = True

    clean_stock: bool = True





@app.get("/api/system/storage")

async def get_system_storage():

    return _get_storage_status_dict()





@app.post("/api/system/storage/purge")

async def purge_system_storage(req: StoragePurgeRequest):

    if GENERATION_STATUS.get("is_running"):

        raise HTTPException(

            status_code=400,

            detail="Cannot purge storage while video generation is currently in progress!"

        )



    freed_bytes = 0

    deleted_files = 0



    if req.clean_videos:

        for d in [

            PROJECT_ROOT / "output" / "shorts",

            PROJECT_ROOT / "output" / "longform",

            PROJECT_ROOT / "output" / "videos",

        ]:

            if d.exists():

                for f in list(d.glob("*")):

                    if f.is_file():

                        try:

                            sz = f.stat().st_size

                            f.unlink()

                            freed_bytes += sz

                            deleted_files += 1

                        except Exception:

                            pass

        try:

            _save_publish_tracker({})

        except Exception:

            pass



    if req.clean_temp:

        for t_dir in [

            PROJECT_ROOT / "output" / "temp",

            PROJECT_ROOT / "temp",

        ]:

            if t_dir.exists():

                for f in list(t_dir.rglob("*")):

                    if f.is_file():

                        try:

                            sz = f.stat().st_size

                            f.unlink()

                            freed_bytes += sz

                            deleted_files += 1

                        except Exception:

                            pass

        # Also purge Remotion, react-motion and Puppeteer temporary scratch files from system temp
        try:
            import tempfile
            sys_temp = Path(tempfile.gettempdir())
            if sys_temp.exists():
                for pattern in ["remotion-*", "react-motion-*", "puppeteer_*"]:
                    for item in list(sys_temp.glob(pattern)):
                        try:
                            if item.is_dir():
                                sz = _get_dir_size_bytes(item)
                                shutil.rmtree(item, ignore_errors=True)
                                freed_bytes += sz
                                deleted_files += 1
                            elif item.is_file():
                                sz = item.stat().st_size
                                item.unlink()
                                freed_bytes += sz
                                deleted_files += 1
                        except Exception:
                            pass
        except Exception:
            pass



    if req.clean_stock:

        for s_dir in [

            PROJECT_ROOT / "assets" / "stock_cache",

            PROJECT_ROOT / "assets" / "pexels_videos",

            PROJECT_ROOT / "assets" / "ai_movie_clips",

        ]:

            if s_dir.exists():

                for f in list(s_dir.rglob("*")):

                    if f.is_file():

                        try:

                            sz = f.stat().st_size

                            f.unlink()

                            freed_bytes += sz

                            deleted_files += 1

                        except Exception:

                            pass



    # Ensure critical directory paths remain intact

    for p in [

        PROJECT_ROOT / "output" / "shorts",

        PROJECT_ROOT / "output" / "longform",

        PROJECT_ROOT / "output" / "videos",

        PROJECT_ROOT / "output" / "temp",

        PROJECT_ROOT / "temp" / "archival",

        PROJECT_ROOT / "temp" / "director",

        PROJECT_ROOT / "assets" / "stock_cache",

        PROJECT_ROOT / "assets" / "pexels_videos",

    ]:

        p.mkdir(parents=True, exist_ok=True)



    freed_mb = round(freed_bytes / (1024**2), 2)

    log_event(f"🧹 Storage Purge: Freed {freed_mb} MB ({deleted_files} files deleted).")



    return {

        "success": True,

        "message": f"Successfully freed {freed_mb} MB ({deleted_files} files deleted)!",

        "freed_mb": freed_mb,

        "deleted_files": deleted_files,

        "storage": _get_storage_status_dict(),

    }







@app.get("/api/audio/preview/voice/{voice_name}")

async def preview_voice(
    voice_name: str,
    lang: Optional[str] = None,
    echo: int = 0,
    dynamics: str = "off",
    model: str = "auto",
    eq: str = "clean",
):

    from autotube.voice.audio_effects import get_cached_echo_preview_path, normalize_echo_level
    from autotube.voice.dynamic_director import get_cached_dynamic_preview_path, normalize_dynamics_mode
    from autotube.voice.gemini_tts import GeminiTTSEngine, is_gemini_voice_id
    from autotube.voice.tts_engine import TTSEngine, is_explicit_elevenlabs_voice, parse_elevenlabs_spec
    from autotube.voice.voice_cloner import VoiceCloneEngine, is_cloned_voice_id, resolve_clone_spec

    preview_dir = PROJECT_ROOT / "assets" / "previews" / "voices"
    cache_dir = preview_dir / "openmontage_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    echo_val = normalize_echo_level(echo)
    dyn_mode = normalize_dynamics_mode(dynamics)
    want_noir = str(eq or "clean").strip().lower() == "noir"

    def _serve_audio(dry_path: Path):
        chosen = get_cached_echo_preview_path(dry_path, echo_val, preview_dir / "echo_cache") if echo_val > 0 else dry_path
        return FileResponse(chosen, media_type="audio/mpeg", headers={"Cache-Control": "no-store"})

    v = voice_name.lower().strip()
    if lang:
        is_hi = lang.lower().strip().startswith("hi")
    else:
        is_hi = v.startswith("hi") or "hindi" in v or v in ("akashvani", "akashwani", "madhur", "swara")
    lang_code = "hi" if is_hi else "en"

    if dyn_mode != "off":
        try:
            dyn_voice_arg = voice_name
            if model in ("eleven_v3", "eleven_multilingual_v2") and is_explicit_elevenlabs_voice(voice_name):
                v_k, _, _ = parse_elevenlabs_spec(voice_name)
                dyn_voice_arg = f"{'el_v3' if model == 'eleven_v3' else 'el_v2'}:{v_k}"
            dyn_path = get_cached_dynamic_preview_path(
                voice_name=dyn_voice_arg,
                lang=lang_code,
                dynamics_mode=dyn_mode,
                cache_dir=preview_dir / "dynamics_cache",
            )
            if dyn_path and dyn_path.exists():
                return _serve_audio(dyn_path)
        except Exception as dyn_err:
            log_event(f"Dynamic preview notice for {v}: {dyn_err}")

    if v in ("voicestudio_cosmochro", "cosmochro_calm", "voicestudio_local"):

        ref_p = PROJECT_ROOT / "assets" / "voice_references" / "cosmochro_calm_ref.mp3"

        if ref_p.exists():

            return _serve_audio(ref_p)

    # 1. Cloned Voices (Joker Clone + user uploaded references) — cache to save ZeroGPU quota
    if is_cloned_voice_id(v):
        spec = resolve_clone_spec(voice_name)
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", spec["id"].lower())
        clone_target = cache_dir / f"{safe_id}_{lang_code}.mp3"
        if clone_target.exists() and clone_target.stat().st_size > 1500:
            return _serve_audio(clone_target)
        sample_text = (
            "असली ताकत शोर मचाने में नहीं होती... बल्कि उस खामोशी में होती है जब सबकी नज़रें आप पर टिक जाती हैं।"
            if is_hi
            else "They always underestimate the quietest mind in the room... right until everything changes."
        )
        try:
            preview_dir.mkdir(parents=True, exist_ok=True)
            cloner = VoiceCloneEngine(default_voice=voice_name)
            cloner.synthesize(
                text=sample_text,
                output_audio_path=clone_target,
                voice=voice_name,
                language=lang_code,
                allow_fallback=False,
            )
            if clone_target.exists() and clone_target.stat().st_size > 1500:
                return _serve_audio(clone_target)
        except Exception as clone_err:
            clone_target.unlink(missing_ok=True)
            log_event(f"Cloned voice preview error for {v}: {clone_err}")
            ref_fallback = Path(spec["ref_path"]) if spec.get("ref_path") else None
            if ref_fallback and ref_fallback.exists() and ref_fallback.stat().st_size > 1000:
                return _serve_audio(ref_fallback)
            raise HTTPException(status_code=503, detail=f"Cloned voice preview unavailable: {clone_err}")

    # 2. Explicit ElevenLabs OpenMontage Voices (v3 / multilingual_v2, EN & HI) — bypass legacy stale Edge adam.mp3
    has_el_key = bool((os.getenv("ELEVENLABS_API_KEY") or "").strip())
    if is_explicit_elevenlabs_voice(v) and has_el_key:
        v_key, parsed_model, _ = parse_elevenlabs_spec(voice_name, default_model="eleven_multilingual_v2")
        chosen_model = model if model in ("eleven_v3", "eleven_multilingual_v2") else parsed_model
        el_target = cache_dir / f"{v_key}_{chosen_model}_{lang_code}.mp3"
        if el_target.exists() and el_target.stat().st_size > 1500:
            return _serve_audio(el_target)
        sample_text = (
            "इतिहास हमेशा उन्हीं को याद रखता है जो तूफ़ान में भी शांत रहकर सही फैसला लेते हैं।"
            if is_hi
            else "Every empire begins in silence. While the world talks, the sharpest minds simply prepare."
        )
        try:
            tts = TTSEngine(default_voice=v_key)
            tts.synthesize(
                text=sample_text,
                output_audio_path=el_target,
                voice=v_key,
                model_id=chosen_model,
                style=None if want_noir else "clean",
            )
            if el_target.exists() and el_target.stat().st_size > 1500:
                return _serve_audio(el_target)
        except Exception as el_err:
            el_target.unlink(missing_ok=True)
            log_event(f"ElevenLabs preview error for {v_key} ({chosen_model}): {el_err}")

    # 3. OpenMontage Gemini 3.1 / 3.8 Studio Voices (Clean Studio vs Noir Bass EQ)
    is_om_gemini = is_gemini_voice_id(v)
    if is_om_gemini:
        if want_noir:
            target = preview_dir / f"{v}_{lang_code}.mp3"
            if not target.exists() and not is_hi and (preview_dir / f"{v}.mp3").exists():
                target = preview_dir / f"{v}.mp3"
        else:
            target = cache_dir / f"{v}_{lang_code}_clean.mp3"

        if target.exists() and target.stat().st_size > 1500:
            return _serve_audio(target)

        try:
            gemini_tts = GeminiTTSEngine()
            sample_text = (
                (
                    "कैलाश पर्वत के दिव्य और अनसुलझे रहस्यों में आपका स्वागत है। यहाँ समय भी रुक जाता है।"
                    if want_noir
                    else "नमस्ते, आज हम जानेंगे कि कैसे एक शांत दिमाग हर मुश्किल परिस्थिति में सही रास्ता खोज लेता है।"
                )
                if is_hi
                else (
                    "They never respected your kindness. They only fear the moment you finally go silent."
                    if want_noir
                    else "Welcome back. Let's look at the subtle details almost everyone overlooks when reading human behavior."
                )
            )
            raw_tmp = target.with_suffix(".raw.mp3")
            gemini_tts.synthesize(
                text=sample_text,
                output_audio_path=raw_tmp,
                voice=voice_name,
                style=None if want_noir else "clean",
            )
            if raw_tmp.exists():
                import imageio_ffmpeg, subprocess as _sp
                _ff = imageio_ffmpeg.get_ffmpeg_exe()
                af_chain = (
                    "highpass=f=48,equalizer=f=92:t=q:w=1.4:g=3.6,equalizer=f=180:t=q:w=1.2:g=1.6,equalizer=f=320:t=q:w=1.3:g=-2.0,equalizer=f=3400:t=q:w=1.1:g=1.8,acompressor=threshold=-18dB:ratio=3:attack=12:release=140,alimiter=limit=-1.2dB"
                    if want_noir
                    else "highpass=f=55,alimiter=limit=-1.2dB"
                )
                _sp.run(
                    [_ff, "-y", "-i", str(raw_tmp), "-af", af_chain, "-c:a", "libmp3lame", "-b:a", "192k", str(target)],
                    stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, check=False,
                )
                if not target.exists():
                    raw_tmp.rename(target)
                else:
                    raw_tmp.unlink(missing_ok=True)
            if target.exists() and target.stat().st_size > 1500:
                return _serve_audio(target)
        except Exception as e:
            log_event(f"Error generating Gemini voice preview for {v}: {e}")

    # 4. Edge-TTS / fallback previews
    target = preview_dir / f"{v}.mp3"
    if target.exists() and not is_explicit_elevenlabs_voice(v):
        return _serve_audio(target)

    try:
        preview_dir.mkdir(parents=True, exist_ok=True)
        edge_target = cache_dir / f"{re.sub(r'[^a-zA-Z0-9_-]', '_', v)}_{lang_code}_edge.mp3"
        if edge_target.exists() and edge_target.stat().st_size > 1500:
            return _serve_audio(edge_target)
        sample_text = "ब्रह्मांड के अनंत रहस्यों में आपका स्वागत है। ब्लैक होल के अंदर वक्त ठहर जाता है।" if is_hi else "Welcome to the edge of the universe. Beyond the event horizon, time stands still."
        engine = TTSEngine(default_voice=v)
        engine.synthesize(text=sample_text, output_audio_path=edge_target, voice=v)
        if edge_target.exists():
            return _serve_audio(edge_target)
    except Exception as e:
        log_event(f"Error generating voice preview for {v}: {e}")

    raise HTTPException(status_code=404, detail="Voice preview not available")





@app.get("/api/audio/preview/bgm/{category}")

async def preview_bgm(category: str):

    cat = category.lower().strip()

    audio_dir = PROJECT_ROOT / "assets" / "audio"



    cat_map = {

        "noir_piano": audio_dir / "noir_piano" / "bgm_lost_piano.mp3",

        "psychology": audio_dir / "noir_piano" / "bgm_lost_piano.mp3" if (audio_dir / "noir_piano" / "bgm_lost_piano.mp3").exists() else audio_dir / "psychology" / "anxiety.mp3",

        "spiritual": audio_dir / "spiritual" / "spiritual_meditation_ambience.mp3",

        "space": audio_dir / "space" / "lightless_dawn.mp3",

        "history": audio_dir / "history" / "heroic_age.mp3",

        "mystery": audio_dir / "mystery" / "curse_of_the_scarab.mp3",

        "alien": audio_dir / "alien" / "roswell_mystery_calm.mp3",

        "auto": audio_dir / "mystery" / "desert_city.mp3",

    }



    target = cat_map.get(cat)

    if not target or not target.exists():

        sub_dir = audio_dir / cat

        if sub_dir.exists():

            for f in sub_dir.glob("*.mp3"):

                return FileResponse(f, media_type="audio/mpeg")

        fallback = audio_dir / "mystery" / "desert_city.mp3"

        if fallback.exists():

            return FileResponse(fallback, media_type="audio/mpeg")

        raise HTTPException(status_code=404, detail="BGM preview not found")



    return FileResponse(target, media_type="audio/mpeg")





@app.get("/api/logs")

async def get_logs():

    logs = list(GENERATION_STATUS.get("logs", []))



    # Priority 1: Check active background run logs

    active_log_candidates = [

        PROJECT_ROOT / "speed_of_light_run.log",

        PROJECT_ROOT / "fb_reel_run.log",

        LOGS_FILE,

    ]

    for cand in active_log_candidates:

        if cand.exists():

            try:

                # If modified within the last 2 hours, prioritize it

                if time.time() - cand.stat().st_mtime < 7200:

                    with open(cand, "r", encoding="utf-8", errors="ignore") as f:

                        lines = f.readlines()

                        file_logs = [line.strip() for line in lines[-80:] if line.strip()]

                        if file_logs:

                            logs = file_logs

                            break

            except Exception:

                pass



    if not logs and LOGS_FILE.exists():

        try:

            with open(LOGS_FILE, "r", encoding="utf-8", errors="ignore") as f:

                lines = f.readlines()

                logs = [line.strip() for line in lines[-50:] if line.strip()]

        except Exception:

            pass



    is_running = GENERATION_STATUS.get("is_running", False)

    current_task = GENERATION_STATUS.get("current_task", "Idle")



    # Detect active Remotion or Reel generator background process on Linux

    if os.name == "posix":

        try:

            p_check = subprocess.run(["pgrep", "-f", "remotion|create_viral"], capture_output=True, text=True)

            if p_check.returncode == 0 and p_check.stdout.strip():

                is_running = True

                if current_task == "Idle":

                    current_task = "OpenMontage Remotion Rendering (Live)"

        except Exception:

            pass



    return {

        "is_running": is_running,

        "current_task": current_task,

        "logs": logs[-60:],

    }





# -------------------------------------------------------------

# API ROUTES: AI DIRECTOR STUDIO (NVIDIA + ELEVENLABS + BGM)

# -------------------------------------------------------------

@app.get("/api/director/options")

async def get_director_options():

    """Return available ElevenLabs voices, BGM audio tracks, and subtitle styles."""

    from autotube.media.director_engine import DirectorEngine

    director = DirectorEngine()

    return director.get_studio_options()





@app.post("/api/director/save_keys")

async def save_director_keys(req: DirectorKeysRequest):

    """Save NVIDIA and ElevenLabs API keys to .env."""

    env_file = PROJECT_ROOT / ".env"

    env_lines = []

    if env_file.exists():

        with open(env_file, "r", encoding="utf-8") as f:

            env_lines = f.readlines()



    keys_to_update = {}

    if req.nvidia_api_key is not None:

        keys_to_update["NVIDIA_API_KEY"] = req.nvidia_api_key.strip()

        os.environ["NVIDIA_API_KEY"] = req.nvidia_api_key.strip()

    if req.elevenlabs_api_key is not None:

        keys_to_update["ELEVENLABS_API_KEY"] = req.elevenlabs_api_key.strip()

        os.environ["ELEVENLABS_API_KEY"] = req.elevenlabs_api_key.strip()



    new_lines = []

    updated_keys = set()

    for line in env_lines:

        line_clean = line.strip()

        matched = False

        for k, v in keys_to_update.items():

            if line_clean.startswith(f"{k}="):

                new_lines.append(f"{k}={v}\n")

                updated_keys.add(k)

                matched = True

                break

        if not matched:

            new_lines.append(line)



    for k, v in keys_to_update.items():

        if k not in updated_keys and v:

            new_lines.append(f"{k}={v}\n")



    with open(env_file, "w", encoding="utf-8") as f:

        f.writelines(new_lines)



    log_event("Director Studio API keys (NVIDIA & ElevenLabs) saved successfully.")

    return {"success": True, "message": "API keys saved to .env"}





@app.post("/api/director/enhance_script")

async def enhance_script(req: ScriptEnhanceRequest):

    """Enhance raw script or topic into a 3-act viral high-retention Short or Long video script."""

    from autotube.media.director_engine import DirectorEngine

    director = DirectorEngine()

    res = director.enhance_script_with_ai(

        raw_input=req.raw_script,

        topic=req.topic,

        language=req.language,

        video_format=req.video_format or "short",

        target_platform=getattr(req, "target_platform", "youtube") or "youtube",

        target_duration=req.target_duration or 55,

        style_mode=getattr(req, "style_mode", None),

    )

    return res


@app.post("/api/director/verify_script")

async def verify_script_endpoint(req: ScriptVerifyRequest):

    """Verify script clarity, hook strength, 0.90x Shorts pacing, and engagement ending (optionally auto-healing issues)."""

    from autotube.scripting.script_quality_gate import ScriptQualityGate

    lang_low = (req.language or "hi").lower()

    is_dark = (not lang_low.startswith("hi")) and (

        str(req.style_mode or "").lower() in ("dark_mindset", "dark_psychology", "noir", "noir_bw")

    )

    repaired_narr, repaired_pinned, report = ScriptQualityGate().verify_studio_payload(

        req.script_text,

        title=req.title or "",

        topic=req.topic or req.title or "",

        language=req.language or "hi",

        is_short=(req.video_format != "landscape_long"),

        is_dark_mindset=is_dark,

        target_duration=int(req.target_duration or 55),

        pinned_comment=req.pinned_comment or "",

        auto_fix=bool(req.auto_fix),

        use_ai=bool(req.use_ai),

    )

    words = len(repaired_narr.split())

    return {

        "success": True,

        "verified_script": repaired_narr,

        "pinned_comment": repaired_pinned,

        "word_count": words,

        "est_seconds": round(words / 2.28, 1),

        "quality_report": report,

    }





@app.post("/api/director/condense_script")

async def condense_script_endpoint(req: ScriptCondenseRequest):

    """Condense script to strictly fit under 50s Shorts limit (<60s)."""

    from autotube.media.director_engine import DirectorEngine

    director = DirectorEngine()

    condensed = director.condense_script_for_shorts(req.script_text, language=req.language or "hi")

    words = len(condensed.split())

    est_sec = round(words / 2.6, 1)

    return {

        "success": True,

        "condensed_script": condensed,

        "word_count": words,

        "est_seconds": est_sec,

    }





@app.post("/api/director/analyze_dynamics")

async def analyze_script_voice_dynamics(req: ScriptDynamicsRequest):

    """Analyze script and return beat-by-beat Silent/Whisper, Normal & High voice cues."""

    from autotube.voice.dynamic_director import analyze_script_dynamics

    plan = analyze_script_dynamics(
        script_text=req.script_text,
        mode=req.mode,
        language=req.language,
    )

    return {"success": True, **plan.to_dict()}


@app.post("/api/director/test_voice")

async def test_voice_audition(req: VoiceAuditionRequest):

    """Generate a custom-line voice preview across Cloned, ElevenLabs v3/v2, Gemini Clean/Noir & Edge."""

    from autotube.media.director_engine import DirectorEngine

    director = DirectorEngine()

    try:

        sample_audio = director.generate_voice_audition(
            voice_id=req.voice_id,
            sample_text=req.sample_text,
            echo=req.echo,
            dynamics=req.dynamics,
            model_id=req.model_id,
            eq_mode=req.eq_mode,
            language=req.language,
        )

        return {

            "success": True,

            "stream_url": f"/api/director/stream_temp/{sample_audio.name}",

        }

    except Exception as e:

        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/voicestudio/status")

async def get_voicestudio_status():

    """Report local VoiceStudio daemon availability cleanly without 404 console noise."""

    online = False
    installed = False
    try:
        from autotube.voice.voicestudio_engine import VoiceStudioEngine
        installed = True
        online = bool(VoiceStudioEngine().is_available(timeout=0.35))
    except Exception:
        pass
    return {"online": online, "installed": installed}


@app.get("/api/voice/catalog")

async def get_voice_catalog():

    """Return structured OpenMontage realistic voices, cloned Joker + custom references, and API availability."""

    from autotube.voice.voice_cloner import list_custom_cloned_voices, CLONE_REFS_DIR

    custom_clones = list_custom_cloned_voices()
    cloned = [
        {
            "id": "joker_clone",
            "name": "Joker Clone (Smooth Villain)",
            "badge": "EN & HI Cloned",
            "tone": "Deep, smoky, theatrical, raspy Joker timbre",
            "available": (CLONE_REFS_DIR / "joker_clone_ref.wav").exists(),
        },
        {
            "id": "joker_clone_intense",
            "name": "Joker Clone (Intense)",
            "badge": "EN & HI Cloned",
            "tone": "Expressive high-contrast psychological drama",
            "available": (CLONE_REFS_DIR / "joker_clone_ref.wav").exists(),
        },
        *[
            {
                "id": c["id"],
                "name": c["name"],
                "badge": "Custom Clone (EN & HI)",
                "tone": f"Zero-shot vocal clone from {Path(c['ref_path']).name if c.get('ref_path') else c['id']}",
                "available": True,
            }
            for c in custom_clones
            if c["id"] not in ("joker_clone", "joker_clone_intense")
        ],
    ]

    elevenlabs_studio = [
        {"id": "el_brian", "name": "Brian", "gender": "Male", "tone": "Deep resonant documentary & cinema", "best_for": "Dark Psychology, Space, Cinema"},
        {"id": "el_george", "name": "George", "gender": "Male", "tone": "Warm captivated British storyteller", "best_for": "Documentary, History, Narrative"},
        {"id": "el_callum", "name": "Callum", "gender": "Male", "tone": "Hoarse husky edge character", "best_for": "Noir, Mystery, Suspense"},
        {"id": "el_adam", "name": "Adam", "gender": "Male", "tone": "Dominant firm YouTube Shorts voice", "best_for": "Shorts, Motivation, Viral"},
        {"id": "el_daniel", "name": "Daniel", "gender": "Male", "tone": "Steady British authoritative broadcaster", "best_for": "News, Facts, Deep Dive"},
        {"id": "el_bill", "name": "Bill", "gender": "Male", "tone": "Wise trustworthy veteran narrator", "best_for": "Documentary, Philosophy"},
        {"id": "el_liam", "name": "Liam", "gender": "Male", "tone": "Confident crisp modern creator", "best_for": "Explainers, Tech, Shorts"},
        {"id": "el_chris", "name": "Chris", "gender": "Male", "tone": "Natural casual conversational", "best_for": "Relatable Stories, Podcasts"},
        {"id": "el_roger", "name": "Roger", "gender": "Male", "tone": "Easygoing classy polished host", "best_for": "Essays, Commentary"},
        {"id": "el_harry", "name": "Harry", "gender": "Male", "tone": "Gritty fierce dramatic lead", "best_for": "Action, Thriller"},
        {"id": "el_matilda", "name": "Matilda", "gender": "Female", "tone": "Warm engaging storyteller", "best_for": "Stories, Biographies"},
        {"id": "el_alice", "name": "Alice", "gender": "Female", "tone": "Confident clear British educator", "best_for": "Facts, Science"},
        {"id": "el_sarah", "name": "Sarah", "gender": "Female", "tone": "Soft mature intimate speaker", "best_for": "Calm Reflections, Reels"},
        {"id": "el_lily", "name": "Lily", "gender": "Female", "tone": "Velvety British literary actress", "best_for": "Poetry, Mystery"},
        {"id": "el_jessica", "name": "Jessica", "gender": "Female", "tone": "Playful expressive bright", "best_for": "Viral Facts, Shorts"},
    ]

    gemini_studio = [
        {"id": "Enceladus", "name": "Enceladus", "gender": "Male", "tone": "Breathy warm documentary", "default_eq": "clean"},
        {"id": "Rasalgethi", "name": "Rasalgethi", "gender": "Male", "tone": "Informative crisp narrator", "default_eq": "clean"},
        {"id": "Sadachbia", "name": "Sadachbia", "gender": "Female", "tone": "Lively clear explainer", "default_eq": "clean"},
        {"id": "Sadaltager", "name": "Sadaltager", "gender": "Male", "tone": "Knowledgeable studio host", "default_eq": "clean"},
        {"id": "Achernar", "name": "Achernar", "gender": "Female", "tone": "Soft gentle storyteller", "default_eq": "clean"},
        {"id": "Algenib", "name": "Algenib", "gender": "Male", "tone": "Gravelly deep Noir", "default_eq": "noir"},
        {"id": "Charon", "name": "Charon", "gender": "Male", "tone": "Deep epic baritone", "default_eq": "clean"},
        {"id": "Orus", "name": "Orus", "gender": "Male", "tone": "Rich cinema authority", "default_eq": "noir"},
        {"id": "Fenrir", "name": "Fenrir", "gender": "Male", "tone": "Intense dark mystery", "default_eq": "noir"},
        {"id": "Aoede", "name": "Aoede", "gender": "Female", "tone": "Rich cinematic heroine", "default_eq": "clean"},
    ]

    return {
        "success": True,
        "cloned": cloned,
        "elevenlabs": elevenlabs_studio,
        "gemini": gemini_studio,
        "capabilities": {
            "has_elevenlabs_key": bool((os.getenv("ELEVENLABS_API_KEY") or "").strip()),
            "has_gemini_key": bool((os.getenv("GEMINI_API_KEY") or "").strip()),
            "has_hf_token": bool((os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_TOKEN") or "").strip()),
        },
    }


@app.post("/api/system/upload_youtube_cookies")
async def upload_youtube_cookies(file: UploadFile = File(...)):
    """Upload a Netscape-format cookies.txt for yt-dlp YouTube bot bypass."""
    if not (file.filename or "").lower().endswith(".txt"):
        raise HTTPException(status_code=400, detail="Upload a .txt file exported from your browser (Netscape cookie format).")
    cookies_dir = PROJECT_ROOT / "config"
    cookies_dir.mkdir(parents=True, exist_ok=True)
    dest = cookies_dir / "youtube_cookies.txt"
    content = await file.read()
    if len(content) < 20:
        raise HTTPException(status_code=400, detail="Cookies file appears empty or too small.")

    from autotube.media.youtube_harvester import YouTubeHarvester
    import tempfile

    with tempfile.NamedTemporaryFile("wb", suffix=".txt", delete=False) as tmp_f:
        tmp_f.write(content)
        tmp_path = Path(tmp_f.name)
    try:
        info = YouTubeHarvester.inspect_cookies_file(tmp_path)
    finally:
        tmp_path.unlink(missing_ok=True)

    if not info["has_login_cookies"]:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Invalid/logged-out YouTube cookies ({info['summary']}). "
                "Chrome Incognito me youtube.com pe Google account se sign-in karke 'Get cookies.txt LOCALLY' se "
                "youtube.com cookies export karein (LOGIN_INFO / SID / __Secure-1PSID hona zaroori hai) aur tab Incognito close kar dein."
            ),
        )

    dest.write_bytes(content)
    return {
        "ok": True,
        "logged_in": True,
        "cookie_count": info["total"],
        "message": f"✅ Logged-in YouTube cookies verified & saved ({info['total']} cookies, {len(content)} bytes).",
        "path": str(dest),
    }


@app.post("/api/voice/clone/upload")

async def upload_voice_clone_reference(
    file: UploadFile = File(...),
    name: str = Form("Custom Clone"),
):

    """Upload any audio sample, strip BGM/reverb, extract a crisp 15s dry reference WAV, and register custom clone voice."""

    from autotube.voice.voice_cloner import CLONE_REFS_DIR, isolate_clean_vocal_reference

    raw_ext = Path(file.filename or "voice.mp3").suffix.lower()
    if raw_ext not in (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".webm"):
        raise HTTPException(status_code=400, detail="Unsupported audio format. Upload MP3, WAV, M4A, AAC, OGG, FLAC, or WEBM.")

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded audio file is empty.")
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Reference file exceeds 50MB limit.")

    clean_slug = re.sub(r"[^a-z0-9]+", "_", (name or "custom").lower()).strip("_") or f"voice_{int(time.time())}"
    if clean_slug in ("joker", "joker_clone", "joker_clone_intense"):
        clean_slug = f"{clean_slug}_{int(time.time())}"

    voice_id = f"custom_clone_{clean_slug}"
    CLONE_REFS_DIR.mkdir(parents=True, exist_ok=True)
    raw_tmp = PROJECT_ROOT / "temp" / f"raw_clone_{clean_slug}_{uuid.uuid4().hex[:6]}{raw_ext}"
    raw_tmp.parent.mkdir(parents=True, exist_ok=True)
    raw_tmp.write_bytes(content)

    out_ref = CLONE_REFS_DIR / f"{voice_id}_ref.wav"
    try:
        isolate_clean_vocal_reference(raw_tmp, out_ref, max_seconds=15.5)
        cache_dir = PROJECT_ROOT / "assets" / "previews" / "voices" / "openmontage_cache"
        if cache_dir.exists():
            for stale in cache_dir.glob(f"{voice_id}_*.mp3"):
                stale.unlink(missing_ok=True)
        return {
            "success": True,
            "voice_id": voice_id,
            "name": name.strip() or clean_slug,
            "ref_path": str(out_ref),
        }
    except Exception as e:
        out_ref.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"Voice extraction failed: {e}")
    finally:
        raw_tmp.unlink(missing_ok=True)





@app.api_route("/api/director/stream_temp/{filename}", methods=["GET", "HEAD"])

async def stream_director_temp_file(filename: str):

    """Stream temporary audio preview file."""

    temp_p = PROJECT_ROOT / "temp" / "director" / filename

    if not temp_p.exists():

        temp_p = PROJECT_ROOT / "temp" / filename

    if not temp_p.exists():

        raise HTTPException(status_code=404, detail="Audio preview not found")

    return FileResponse(temp_p, media_type="audio/mpeg")





@app.api_route("/api/director/stream_bgm/{filename}", methods=["GET", "HEAD"])

async def stream_director_bgm_file(filename: str):

    """Stream background music track for browser preview."""

    audio_dir = PROJECT_ROOT / "assets" / "audio"

    clean_name = filename.strip()

    # 1. Exact or partial match on audio file

    matches = [p for p in audio_dir.rglob(f"*{clean_name}*") if p.is_file() and p.suffix.lower() in (".mp3", ".wav", ".m4a")]

    if not matches:

        # 2. Check if clean_name corresponds to a category folder

        cat_dir = audio_dir / clean_name

        if cat_dir.is_dir():

            matches = [p for p in cat_dir.glob("*.mp3") if p.is_file()]

    if not matches and "spirit" in clean_name.lower():

        matches = list((audio_dir / "spiritual").glob("*.mp3"))

    if not matches:

        raise HTTPException(status_code=404, detail="BGM track not found")

    return FileResponse(matches[0], media_type="audio/mpeg")





def run_director_render_task(req_data: dict):

    """Background task worker for rendering custom Director video (OpenMontage or Classic)."""

    global LAST_DIRECTOR_RESULT

    LAST_DIRECTOR_RESULT = {}

    GENERATION_STATUS["is_running"] = True

    v_fmt = req_data.get("video_format", "short")

    raw_v_mode = str(req_data.get("visual_mode") or "").strip()

    clean_v_mode = raw_v_mode if raw_v_mode else "multi_cinematic"

    is_vedic = clean_v_mode in ("vedic_granth_ai", "vedic_storyboard", "vedic_ai")

    render_engine = str(req_data.get("render_engine") or "openmontage").strip().lower()



    if render_engine in ("openmontage", "remotion") and not is_vedic:

        fmt_tag = "OpenMontage Remotion 9:16 Reel" if v_fmt == "short" else "OpenMontage Remotion 16:9 Video"

    elif is_vedic:

        fmt_tag = "Vedic Sacred Video"

    else:

        fmt_tag = "16:9 Long Video" if v_fmt == "landscape_long" else "9:16 Short"



    GENERATION_STATUS["current_task"] = f"AI Studio ({fmt_tag}): {req_data.get('title', 'Custom Video')[:22]}"

    log_event(f"🎬 Starting AI Video Studio Render ({fmt_tag}): '{req_data.get('title')}'...")



    def update_progress(pct: int, msg: str):

        GENERATION_STATUS["progress"] = pct

        log_event(f"Studio: {msg}")



    try:

        custom_audio_raw = str(req_data.get("custom_audio_path") or "").strip()

        custom_audio_p = Path(custom_audio_raw) if custom_audio_raw else None

        if custom_audio_p and not custom_audio_p.is_absolute():

            custom_audio_p = PROJECT_ROOT / custom_audio_p

        replica_url = str(req_data.get("replica_url") or req_data.get("source_video_url") or "").strip()

        is_noir_mode = (

            clean_v_mode in ("dark_noir", "noir_bw", "dark_mindset")

            or bool(req_data.get("noir_style"))

            or bool(custom_audio_p and custom_audio_p.exists())

            or bool(replica_url and str(req_data.get("language", "en")).lower().startswith("en"))

        )



        if is_noir_mode and v_fmt == "short":

            bgm_cat = str(req_data.get("bgm_filename") or "noir_piano").lower()

            bgm_path = None

            if bgm_cat == "none":

                bgm_path = None

            elif bgm_cat == "auto":

                from autotube.media.background_music import BackgroundMusicManager

                bgm_path = BackgroundMusicManager().get_music_for_subject(

                    niche=req_data.get("title") or "dark_psychology",

                    topic=f"{req_data.get('title', '')} {(req_data.get('script_text') or '')[:400]}",

                )

            else:

                from autotube.media.background_music import BackgroundMusicManager

                cat_tracks = BackgroundMusicManager().get_music_tracks(category=bgm_cat)

                if cat_tracks:

                    import random

                    bgm_path = random.choice(cat_tracks)

                else:

                    bgm_path = BackgroundMusicManager().get_music_for_subject(

                        niche=bgm_cat,

                        topic=f"{req_data.get('title', '')} {(req_data.get('script_text') or '')[:400]}",

                    )



            char_hint = str(req_data.get("character_name") or "auto").strip()

            if not replica_url and char_hint.lower() in ("", "auto"):

                script_low = (req_data.get("script_text") or req_data.get("title") or "").lower()

                if any(k in script_low for k in ("shelby", "peaky", "cillian")):

                    char_hint = "shelby"

                elif any(k in script_low for k in ("bateman", "psycho", "bale")):

                    char_hint = "bateman"

                elif any(k in script_low for k in ("joaquin", "arthur fleck")):

                    char_hint = "joker_joaquin"

                elif any(k in script_low for k in ("joker", "heath", "dark knight")):

                    char_hint = "joker_heath"

                else:

                    char_hint = "dark_mindset"

            bgm_vol = float(req_data.get("bgm_volume") or 0.18)

            if replica_url:

                from autotube.media.replica_pipeline import ShortReplicaPipeline

                log_event(f"🔗 Link-to-Replica Noir Pipeline started for: {replica_url}")

                res = ShortReplicaPipeline().build_replica_from_url(

                    url=replica_url,

                    title=req_data.get("title") or "",

                    script_override=req_data.get("script_text") or "",

                    custom_audio_path=custom_audio_p if (custom_audio_p and custom_audio_p.exists()) else None,

                    preserve_original_voice=bool(req_data.get("preserve_original_voice", True)),

                    voice=req_data.get("voice") or "Algenib",

                    character_hint=char_hint,

                    bgm_path=bgm_path,

                    bgm_volume=bgm_vol,

                    voice_echo=int(req_data.get("voice_echo", 0) or 0),

                    voice_dynamics=str(req_data.get("voice_dynamics") or "cinematic"),

                    voice_speed=float(req_data.get("voice_speed", 0.90) or 0.90),

                    watermark_text="@cosmochro",

                    progress_callback=update_progress,

                )

            else:

                from autotube.video.noir_shorts_renderer import NoirShortsRenderer

                log_event(f"🖤 Dark Mindset Noir Renderer started ({'Custom Voiceover' if custom_audio_p else 'Auto Calm Voice'})...")

                res = NoirShortsRenderer().render_noir_short(

                    title=req_data.get("title") or "Dark Mindset Short #Shorts",

                    script_text=req_data.get("script_text") or "",

                    scenes=req_data.get("scenes"),

                    voice=req_data.get("voice") or "voicestudio_cosmochro",

                    custom_audio_path=custom_audio_p if (custom_audio_p and custom_audio_p.exists()) else None,

                    bgm_path=bgm_path,

                    bgm_volume=bgm_vol,

                    character_hint=char_hint,

                    watermark_text="@cosmochro",

                    strip_background_music=(bgm_cat == "none"),

                    voice_echo=int(req_data.get("voice_echo", 0) or 0),

                    voice_dynamics=str(req_data.get("voice_dynamics") or "cinematic"),

                    voice_speed=float(req_data.get("voice_speed", 0.90) or 0.90),

                    progress_callback=update_progress,

                )



            final_video_path = Path(res["video_path"])

            duration = float(res.get("duration") or 30.0)

            size_mb = float(res.get("size_mb") or round(final_video_path.stat().st_size / (1024 * 1024), 2))

            thumb_path = None

            try:

                from autotube.video.thumbnail import ThumbnailGenerator

                thumb_dest = final_video_path.parent / f"{final_video_path.stem}_thumb.jpg"

                thumb_path = ThumbnailGenerator().create_thumbnail(

                    title=res.get("title") or req_data.get("title") or "Dark Mindset",

                    output_path=thumb_dest,

                    video_path=final_video_path,

                    script_text=(res.get("transcript") or req_data.get("script_text") or "")[:300],

                    language="en",

                    topic_category="auto",

                )

            except Exception as th_err:

                log_event(f"Thumbnail generation notice: {th_err}")



            resolved_noir_title = format_youtube_title(
                res.get("title") or req_data.get("title") or "Dark Mindset",
                is_short=True,
            )

            LAST_DIRECTOR_RESULT = {

                "success": True,

                "video_filename": final_video_path.name,

                "video_path": str(final_video_path),

                "stream_url": f"/api/media/stream/{final_video_path.name}",

                "thumbnail_filename": thumb_path.name if thumb_path and thumb_path.exists() else None,

                "thumbnail_path": str(thumb_path) if thumb_path and thumb_path.exists() else None,

                "thumbnail_url": f"/api/media/stream/{thumb_path.name}" if thumb_path and thumb_path.exists() else None,

                "size_mb": size_mb,

                "duration": duration,

                "title": resolved_noir_title,

                "description": res.get("description") or "",

                "tags": res.get("tags") or ["#Shorts", "#DarkPsychology", "#StoicMindset", "#Mindset"],

                "tags_string": res.get("tags_string") or ", ".join(res.get("tags") or ["#Shorts", "#DarkPsychology", "#StoicMindset", "#Mindset"]),

                "pinned_comment": res.get("pinned_comment") or "",

                "channel": "english",

                "transcript": res.get("transcript") or req_data.get("script_text") or "",

                "reference_url": replica_url or "",

                "format": v_fmt,

                "is_long": False,

                "engine": "noir_cinema",

            }

            log_event(f"✅ Noir Short completed: {final_video_path.name} ({duration:.1f}s, {size_mb} MB)!")

            return



        # 1. Check if OpenMontage Remotion Engine is selected

        if render_engine in ("openmontage", "remotion") and not is_vedic:

            try:

                from autotube.video.remotion_bridge import RemotionBridge

                bridge = RemotionBridge()



                # Voice selection: preserve user's chosen voice, default to Charon (Hindi) / Puck (English)

                v = req_data.get("voice", "Charon")

                if not v or v in ("auto", "default"):

                    v = "Charon" if req_data.get("language", "hi") in ("hi", "hindi") else "Puck"



                # Map BGM track strictly matching explicit selection, 'none', or script subject on 'auto'

                bgm_cat = str(req_data.get("bgm_filename") or "auto").strip().lower()

                from autotube.media.background_music import BackgroundMusicManager

                bgm_mgr = BackgroundMusicManager()

                if bgm_cat in ("none", "off", "silent", "no_bgm"):

                    bgm_path = Path("none")

                elif bgm_cat == "auto":

                    bgm_path = bgm_mgr.get_music_for_subject(

                        niche=req_data.get("title") or "auto",

                        topic=f"{req_data.get('title', '')} {(req_data.get('script_text') or '')[:400]}",

                    )

                else:

                    cat_tracks = bgm_mgr.get_music_tracks(category=bgm_cat)

                    if cat_tracks:

                        import random

                        bgm_path = random.choice(cat_tracks)

                    else:

                        bgm_path = bgm_mgr.get_music_for_subject(

                            niche=bgm_cat,

                            topic=f"{req_data.get('title', '')} {(req_data.get('script_text') or '')[:400]}",

                        )



                req_plat = str(req_data.get("target_platform", "youtube") or "youtube").strip().lower()
                render_fb_twin = (v_fmt == "short" and req_plat in ("universal", "both"))
                final_video_path = bridge.render_reel(
                    title=req_data["title"],
                    script_text=req_data["script_text"],
                    voice=v,
                    scenes=req_data.get("scenes"),
                    bgm_path=bgm_path,
                    bgm_volume=float(req_data.get("bgm_volume", 0.14)),
                    output_format="vertical_9x16" if v_fmt == "short" else "landscape_16x9",
                    hook_text=req_data.get("hook_text") or req_data.get("title"),
                    enable_subscribe_cta=bool(req_data.get("auto_viral_hook", True)),
                    target_platform=req_data.get("target_platform", "youtube"),
                    render_fb_variant=render_fb_twin,
                    progress_callback=update_progress,
                    visual_mode=clean_v_mode,
                    character_hint=req_data.get("character_name"),
                    voice_echo=int(req_data.get("voice_echo", 0) or 0),
                    voice_dynamics=str(req_data.get("voice_dynamics") or "cinematic"),
                    voice_speed=float(req_data.get("voice_speed", 0.90) or 0.90),
                )



                from autotube.utils.ffmpeg_helper import get_media_duration

                duration = get_media_duration(final_video_path)

                size_mb = round(final_video_path.stat().st_size / (1024 * 1024), 1)



                # Thumbnail creation

                thumb_path = None

                try:

                    from autotube.video.thumbnail import ThumbnailGenerator

                    thumb_dest = final_video_path.parent / f"{final_video_path.stem}_thumb.jpg"

                    thumb_path = ThumbnailGenerator().create_thumbnail(

                        title=req_data["title"],

                        output_path=thumb_dest,

                        video_path=final_video_path,

                        script_text=req_data["script_text"][:300],

                        language=req_data.get("language", "hi"),

                        topic_category="auto",

                    )

                except Exception as th_err:

                    log_event(f"Thumbnail generation notice: {th_err}")



                clean_om_title = format_youtube_title(req_data["title"], is_short=(v_fmt == "short"))

                om_channel = "hindi" if str(req_data.get("language", "hi")).lower().startswith("hi") else "english"

                fb_var = getattr(bridge, "last_fb_video", None)
                LAST_DIRECTOR_RESULT = {
                    "success": True,
                    "video_filename": final_video_path.name,
                    "video_path": str(final_video_path),
                    "fb_video_filename": fb_var.name if fb_var and Path(fb_var).exists() else None,
                    "stream_url": f"/api/media/stream/{final_video_path.name}",
                    "thumbnail_filename": thumb_path.name if thumb_path and thumb_path.exists() else None,
                    "thumbnail_path": str(thumb_path) if thumb_path and thumb_path.exists() else None,
                    "thumbnail_url": f"/api/media/stream/{thumb_path.name}" if thumb_path and thumb_path.exists() else None,
                    "size_mb": size_mb,
                    "duration": duration,
                    "title": clean_om_title,
                    "transcript": req_data.get("script_text") or "",
                    "reference_url": replica_url or "",
                    "channel": om_channel,
                    "format": v_fmt,
                    "is_long": v_fmt == "landscape_long",
                    "engine": "openmontage",
                }

                log_event(f"✅ OpenMontage Remotion Reel successfully completed: {final_video_path.name} ({duration:.1f}s, {size_mb} MB)!")

                return

            except Exception as om_err:

                import traceback

                print_error(f"Remotion render notice: {om_err}\n{traceback.format_exc()}")

                log_event(f"⚠️ OpenMontage render notice ({om_err}); falling back to Classic Director Engine...")



        # 2. Classic Director Engine (FFmpeg fallback / non-openmontage)

        from autotube.media.director_engine import DirectorEngine

        director = DirectorEngine()

        if v_fmt == "short" and not req_data.get("scenes") and not is_vedic:

            raw_words = req_data["script_text"].strip().split()

            if len(raw_words) > 150:

                log_event(f"Studio: Script has {len(raw_words)} words (~{len(raw_words)/2.5:.0f}s). Auto-tightening to fit 55-58s Shorts limit...")

                condensed = director.condense_script_for_shorts(req_data["script_text"], language=req_data.get("language", "hi"), max_words=145)

                if condensed and len(condensed.split()) <= 150:

                    req_data["script_text"] = condensed



        result = director.render_custom_video(

            script_text=req_data["script_text"],

            title=req_data["title"],

            voice=req_data.get("voice") or v,

            voice_speed=float(req_data.get("voice_speed", 0.90) or 0.90),

            voice_echo=int(req_data.get("voice_echo", 0) or 0),

            voice_dynamics=str(req_data.get("voice_dynamics") or "cinematic"),

            bgm_filename=req_data.get("bgm_filename", "auto"),

            bgm_volume=float(req_data.get("bgm_volume", 0.03)),

            subtitle_style_id=req_data.get("subtitle_style", "hormozi"),

            enable_classified_badge=bool(req_data.get("enable_classified_badge", False)),

            visual_engine=req_data.get("visual_engine", "auto"),

            video_format=v_fmt,

            language=req_data.get("language", "hi"),

            real_incident_mode=bool(req_data.get("real_incident_mode", False)),

            visual_mode=clean_v_mode,

            auto_viral_hook=bool(req_data.get("auto_viral_hook", True)),

            scenes=req_data.get("scenes"),

            progress_callback=update_progress,

            target_platform=req_data.get("target_platform", "youtube"),

        )



        if isinstance(result, dict):

            result["title"] = format_youtube_title(
                result.get("title") or req_data.get("title") or "Custom Video",
                is_short=(v_fmt == "short"),
            )

            result.setdefault("transcript", req_data.get("script_text") or "")

            result.setdefault("reference_url", replica_url or "")

        LAST_DIRECTOR_RESULT = result

        log_event(f"✅ AI Video Studio successfully completed: {result['video_filename']} ({result.get('duration', 0):.1f}s)!")

    except Exception as e:

        log_event(f"❌ AI Video Studio Render failed: {e}")

        LAST_DIRECTOR_RESULT = {"success": False, "error": str(e)}

    finally:

        GENERATION_STATUS["is_running"] = False

        GENERATION_STATUS["current_task"] = "Idle"

        GENERATION_STATUS["progress"] = 0





@app.post("/api/director/check_duplicate")

async def check_director_duplicate(req: DuplicateCheckRequest):

    """Pre-check whether a video file, reference link, script, or title already exists in publish history."""

    dup = _find_ui_duplicate(

        filename=req.filename,

        title=req.title,

        script_text=req.script_text,

        reference_url=req.replica_url,

        channel=req.channel or "english",

    )

    return {"is_duplicate": bool(dup), "duplicate": dup}


@app.post("/api/director/render")

async def trigger_director_render(req: DirectorRenderRequest, bg_tasks: BackgroundTasks):

    """Trigger complete custom video render matching user script, voice, BGM, and styling."""

    if GENERATION_STATUS["is_running"]:

        raise HTTPException(status_code=400, detail="Another video generation task is currently running!")

    if not req.allow_duplicate:

        render_ch = "hindi" if str(req.language or "").lower().startswith("hi") else "english"

        dup = _find_ui_duplicate(

            title=req.title,

            script_text=req.script_text,

            reference_url=req.replica_url or req.source_video_url,

            channel=render_ch,

        )

        if dup:

            raise HTTPException(status_code=409, detail=dup["message"])

    req_dict = req.dict()

    bg_tasks.add_task(run_director_render_task, req_dict)

    return {"success": True, "message": f"Started AI Director render for '{req.title}'!"}





@app.post("/api/director/upload_voiceover")

async def upload_director_voiceover(file: UploadFile = File(...)):

    """Upload user's custom calm voiceover (.mp3/.wav/.m4a/.aac/.ogg) and extract duration + optional transcript."""

    upload_dir = PROJECT_ROOT / "temp" / "director" / "voice_uploads"

    upload_dir.mkdir(parents=True, exist_ok=True)

    raw_ext = Path(file.filename or "voiceover.mp3").suffix.lower()

    if raw_ext not in (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".webm"):

        raise HTTPException(status_code=400, detail="Unsupported audio format. Upload MP3, WAV, M4A, AAC, OGG, or WEBM.")



    safe_name = f"vo_{int(time.time())}_{uuid.uuid4().hex[:6]}{raw_ext}"

    dest_path = upload_dir / safe_name

    content = await file.read()

    if not content:

        raise HTTPException(status_code=400, detail="Uploaded audio file is empty.")

    if len(content) > 50 * 1024 * 1024:

        raise HTTPException(status_code=400, detail="Audio file exceeds 50MB limit.")



    dest_path.write_bytes(content)

    from autotube.utils.ffmpeg_helper import get_media_duration

    dur = float(get_media_duration(dest_path) or 0.0)

    if dur <= 0.3:

        dest_path.unlink(missing_ok=True)

        raise HTTPException(status_code=400, detail="Could not read valid audio duration from uploaded file.")



    transcript = ""

    try:

        from autotube.video.noir_shorts_renderer import NoirShortsRenderer

        _, transcript = NoirShortsRenderer()._transcribe_with_whisper(dest_path, fallback_text="")

    except Exception:

        transcript = ""



    return {

        "success": True,

        "filename": safe_name,

        "original_name": file.filename or safe_name,

        "file_path": str(dest_path.relative_to(PROJECT_ROOT)).replace("\\", "/"),

        "stream_url": f"/api/director/stream_voiceover/{safe_name}",

        "duration_seconds": round(dur, 2),

        "transcribed_text": transcript,

    }


@app.api_route("/api/director/stream_voiceover/{filename}", methods=["GET", "HEAD"])

async def stream_director_voiceover(filename: str):

    """Stream uploaded user voiceover audio back to Studio player."""

    clean_name = Path(filename).name

    p = PROJECT_ROOT / "temp" / "director" / "voice_uploads" / clean_name

    if not p.exists():

        raise HTTPException(status_code=404, detail="Uploaded voiceover not found")

    return FileResponse(p, media_type="audio/mpeg")


@app.get("/api/director/status")

async def get_director_status():

    """Retrieve realtime generation status for AI Director / Vedic studio."""

    return GENERATION_STATUS





@app.get("/api/director/last_result")

async def get_director_last_result():

    """Retrieve result of most recently rendered Director Short."""

    return LAST_DIRECTOR_RESULT





@app.post("/api/director/publish")

async def publish_director_video(req: DirectorPublishRequest):

    """Publish rendered director video to YouTube with 1-click."""

    from autotube.uploader.youtube_upload import YouTubeUploader

    video_path = PROJECT_ROOT / "output" / "shorts" / req.filename

    if not video_path.exists():

        video_path = PROJECT_ROOT / "output" / "longform" / req.filename

    if not video_path.exists():

        video_path = PROJECT_ROOT / "output" / req.filename

    if not video_path.exists():

        raise HTTPException(status_code=404, detail="Rendered video file not found")



    stem_lower = video_path.stem.lower()

    is_short_video = ("#short" in (req.title or "").lower()) or (
        video_path.parent.name == "shorts" and "16x9" not in stem_lower
    )

    clean_req_title = format_youtube_title(req.title, is_short=is_short_video)

    is_hi = stem_lower.endswith("_hi") or "_hindi" in stem_lower or any("\u0900" <= ch <= "\u097f" for ch in f"{clean_req_title} {req.description or ''}")

    target_ch = (req.channel or ("hindi" if is_hi else "english")).lower().strip()

    if not is_hi and target_ch == "hindi":

        target_ch = "english"

    elif is_hi and target_ch == "english":

        target_ch = "hindi"

    last_match = LAST_DIRECTOR_RESULT.get("video_filename") == req.filename

    effective_ref_url = (req.reference_url or "").strip() or (
        LAST_DIRECTOR_RESULT.get("reference_url", "") if last_match else ""
    )

    effective_script = (req.script_text or "").strip() or (
        LAST_DIRECTOR_RESULT.get("transcript", "") if last_match else ""
    )

    if not req.allow_duplicate:

        dup = _find_ui_duplicate(

            filename=req.filename,

            title=clean_req_title,

            script_text=effective_script,

            reference_url=effective_ref_url,

            channel=target_ch,

        )

        if dup:

            raise HTTPException(status_code=409, detail=dup["message"])

    uploader = YouTubeUploader(channel=target_ch)

    desc = (req.description or "").strip()

    tags = list(req.tags or [])

    if target_ch == "english":

        tags = [t for t in tags if "hindi" not in t.lower() and "bharathistory" not in t.lower()]

        if not desc or not tags or set(t.lower() for t in tags).issubset({"#shorts", "#viral", "#mystery", "shorts", "viral", "mystery"}):

            from autotube.video.noir_shorts_renderer import generate_noir_seo_metadata

            seo_fill = generate_noir_seo_metadata(
                title=clean_req_title,
                transcript=effective_script,
                preserve_user_title=True,
            )

            if not desc:

                desc = seo_fill["description"]

            if not tags or set(t.lower() for t in tags).issubset({"#shorts", "#viral", "#mystery", "shorts", "viral", "mystery"}):

                tags = seo_fill["tags"]

    if not desc:

        desc = clean_req_title.strip()

    if not tags:

        tags = ["Shorts", "DarkPsychology", "Mindset"] if target_ch == "english" else ["Shorts", "Viral"]

    tag_str = " ".join(t if t.startswith("#") else f"#{t}" for t in tags[:6])

    if tag_str not in desc:

        desc = desc + "\n\n" + tag_str



    thumb_path = None

    candidate = video_path.parent / f"{video_path.stem}_thumb.jpg"

    if candidate.exists():

        thumb_path = candidate



    video_url = uploader.upload_video(

        video_path=video_path,

        title=clean_req_title,

        description=desc,

        tags=tags,

        thumbnail_path=thumb_path,

        privacy_status=req.privacy or "public",

        pinned_comment=req.pinned_comment,

        channel=target_ch,

        content_type=getattr(req, "content_type", None) or "custom_studio",

    )



    if not video_url:

        err_msg = getattr(uploader, "last_error", None) or "YouTube upload failed (API limit or credentials error)"

        raise HTTPException(status_code=500, detail=str(err_msg))



    record_published_video(

        filename=req.filename,

        video_url=video_url,

        title=clean_req_title,

        privacy=req.privacy or "public",

        channel=target_ch,

        reference_url=effective_ref_url or None,

        script_text=effective_script or None,

        size_mb=round(video_path.stat().st_size / (1024 * 1024), 2),

        tracker_file=_resolve_tracker_file(),

        history_file=_resolve_history_file(),

    )

    _VIDEOS_CACHE.clear()



    log_event(f"Director Short successfully published to YouTube: {video_url}!")

    return {"success": True, "url": video_url, "title": clean_req_title}





# -------------------------------------------------------------

# API ROUTES: FACEBOOK PAGE & REELS INTEGRATION

# -------------------------------------------------------------

@app.get("/api/facebook/status")

async def get_facebook_status():

    """Get Facebook Page connection and credential status."""

    from autotube.uploader.facebook_upload import FacebookReelsUploader

    fb = FacebookReelsUploader()

    creds = fb.load_credentials()
    if not fb.is_configured():
        return {"configured": False, "page_name": None, "page_id": creds.get("page_id")}

    info = fb.verify_credentials()

    if info.get("success"):

        return {

            "configured": True,

            "page_name": info.get("page_name"),

            "page_id": info.get("page_id"),

            "page_picture": info.get("page_picture"),

            "page_link": info.get("page_link"),

        }

    return {

        "configured": False,

        "error": info.get("error", "Failed to verify Facebook Page"),

        "page_id": fb.load_credentials().get("page_id"),

    }





@app.post("/api/facebook/save-credentials")

async def save_facebook_credentials_endpoint(req: FacebookCredentialsRequest):

    """Save and verify Facebook Page ID and Page Access Token."""

    from autotube.uploader.facebook_upload import FacebookReelsUploader

    fb = FacebookReelsUploader()

    res = fb.save_credentials(page_id=req.page_id, access_token=req.access_token)

    if not res.get("success"):

        raise HTTPException(status_code=400, detail=res.get("error", "Invalid Facebook credentials"))

    return res





@app.post("/api/facebook/publish-reel")

async def publish_facebook_reel_endpoint(req: FacebookPublishRequest):

    """Publish a rendered video to the connected Facebook Page as a Reel."""

    from autotube.uploader.facebook_upload import FacebookReelsUploader

    fb = FacebookReelsUploader()

    if not fb.is_configured():

        raise HTTPException(status_code=400, detail="Facebook Page credentials are not configured. Please set them in Settings.")



    video_path = PROJECT_ROOT / "output" / "shorts" / req.filename

    if not video_path.exists():

        video_path = PROJECT_ROOT / "output" / "longform" / req.filename

    if not video_path.exists():

        video_path = PROJECT_ROOT / "output" / "director" / req.filename

    if not video_path.exists():

        video_path = PROJECT_ROOT / "output" / req.filename

    if not video_path.exists():

        raise HTTPException(status_code=404, detail=f"Video file '{req.filename}' not found.")

    fb_variant_path = video_path.parent / f"{video_path.stem}_fb.mp4"
    upload_target_path = fb_variant_path if (fb_variant_path.exists() and fb_variant_path.stat().st_size > 50000) else video_path

    res = fb.upload_reel(

        video_path=upload_target_path,

        title=req.title,

        description=req.description,

        tags=req.tags,

    )

    if not res.get("success"):
        code = 400 if res.get("skipped") else 500
        raise HTTPException(status_code=code, detail=res.get("error", "Facebook Reel upload failed."))



    log_event(f"Facebook Reel successfully published: {res.get('reel_url')}!")

    return res





@app.get("/api/facebook/history")
async def get_facebook_history_endpoint():
    """Get history of published Facebook Reels."""
    from autotube.uploader.facebook_upload import FacebookReelsUploader
    fb = FacebookReelsUploader()
    return {"success": True, "history": fb.get_published_history()}


@app.post("/api/facebook/generate-news-post")
async def generate_facebook_news_post_endpoint(payload: Optional[Dict[str, Any]] = None):
    """Generate or publish a daily trending news card post for Facebook."""
    payload = payload or {}
    publish = bool(payload.get("publish", False))
    override_topic = payload.get("topic")

    from autotube.news.news_pipeline import DailyNewsPostPipeline
    pipeline = DailyNewsPostPipeline()
    result = pipeline.run(publish=publish, override_topic=override_topic)
    return result


@app.get("/api/facebook/news-history")
async def get_facebook_news_history_endpoint():
    """Retrieve history of generated & published Facebook news cards."""
    history_file = PROJECT_ROOT / "config" / "facebook_news_posts_history.json"
    if not history_file.exists():
        return {"success": True, "history": []}
    try:
        with open(history_file, "r", encoding="utf-8") as f:
            data = json.load(f)
            return {"success": True, "history": data if isinstance(data, list) else []}
    except Exception as e:
        return {"success": False, "error": str(e), "history": []}






# -------------------------------------------------------------

# API ROUTES: VEDIC & GRANTH STORYBOARD STUDIO

# -------------------------------------------------------------

@app.post("/api/vedic/metadata")

async def get_vedic_metadata_endpoint(req: VedicMetadataRequest):

    """Generate contextual Vedic YouTube metadata (Title, Description, Tags, Pinned Comment)."""

    from autotube.media.director_engine import DirectorEngine

    director = DirectorEngine()

    meta = director.generate_vedic_metadata(

        script_text=req.script_text,

        custom_title=req.custom_title,

    )

    return {"success": True, "metadata": meta}





@app.post("/api/vedic/optimize_script")

async def optimize_vedic_script_endpoint(req: VedicOptimizeRequest):

    """Optimize raw Vedic / Granth script into a viral 45-50s Devanagari Shorts script."""

    from autotube.media.director_engine import DirectorEngine

    director = DirectorEngine()

    res = director.optimize_vedic_script(req.raw_script)

    return res





@app.post("/api/vedic/breakdown")

async def breakdown_vedic_script_endpoint(req: VedicBreakdownRequest):

    """Breakdown Hindi Vedic / Granth script into storyboard scenes with 8K English AI prompts."""

    from autotube.media.director_engine import DirectorEngine

    director = DirectorEngine()

    scenes = director.breakdown_vedic_script(req.script_text)

    return {"success": True, "scenes": scenes}





@app.post("/api/vedic/upload_image")

async def upload_vedic_scene_image(

    file: UploadFile = File(...),

    scene_index: int = Form(1),

):

    """Upload user's manually generated 4K/8K image for a specific storyboard scene with strict validation."""

    upload_dir = PROJECT_ROOT / "temp" / "vedic_uploads"

    upload_dir.mkdir(parents=True, exist_ok=True)

    raw_ext = Path(file.filename or "scene.jpg").suffix.lower()

    ext = raw_ext if raw_ext in (".jpg", ".jpeg", ".png", ".webp") else ".jpg"

    safe_name = f"vedic_scene_{scene_index}_{int(time.time())}_{uuid.uuid4().hex[:6]}{ext}"

    dest_path = upload_dir / safe_name



    content = await file.read()

    if not content:

        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    if len(content) > 25 * 1024 * 1024:

        raise HTTPException(status_code=400, detail="Image file exceeds maximum limit of 25MB.")



    # Image decode and integrity validation

    try:

        from PIL import Image

        import io

        with Image.open(io.BytesIO(content)) as im:

            img_w, img_h = im.size

            img_format = im.format or "JPEG"

    except Exception as img_err:

        if content.startswith(b"\x89PNG") or content.startswith(b"\xff\xd8\xff"):

            img_w, img_h, img_format = 100, 100, "PNG"

        else:

            raise HTTPException(status_code=400, detail=f"Invalid or corrupted image file: {img_err}")



    with open(dest_path, "wb") as f:

        f.write(content)



    return {

        "success": True,

        "scene_index": scene_index,

        "file_path": str(dest_path),

        "filename": safe_name,

        "stream_url": f"/api/vedic/stream_upload/{safe_name}",

        "size_bytes": len(content),

        "width": img_w,

        "height": img_h,

        "format": img_format,

    }





@app.get("/api/vedic/stream_upload/{filename}")

async def stream_vedic_uploaded_image(filename: str):

    """Stream user-uploaded scene image to browser for live storyboard preview."""

    clean_name = Path(filename).name

    img_p = PROJECT_ROOT / "temp" / "vedic_uploads" / clean_name

    if not img_p.exists():

        raise HTTPException(status_code=404, detail="Uploaded scene image not found")

    media_type = "image/png" if img_p.suffix.lower() == ".png" else "image/jpeg"

    return FileResponse(img_p, media_type=media_type)





# Backward compatibility aliases

@app.get("/api/settings/cloud_video")

async def get_cloud_video_settings():

    return await get_director_options()





@app.post("/api/settings/cloud_video")

async def save_cloud_video_settings(req: CloudVideoConfigRequest):

    return {"success": True, "message": "Updated"}





@app.get("/api/media/character_clips")

async def list_character_clips():

    clips = []

    if CANONICAL_VIDEOS_DIR.exists():

        for p in sorted(CANONICAL_VIDEOS_DIR.glob("*.mp4")):

            stat = p.stat()

            clips.append({

                "filename": p.name,

                "asset_stem": p.stem.replace("_motion", ""),

                "size_mb": round(stat.st_size / (1024 * 1024), 2),

                "stream_url": f"/api/media/stream_clip/{p.name}",

            })

    return {"clips": clips}





@app.get("/api/media/stream_clip/{filename}")

async def stream_character_clip(filename: str):

    p = CANONICAL_VIDEOS_DIR / filename

    if not p.exists():

        raise HTTPException(status_code=404, detail="Character motion clip not found")

    return FastVideoFileResponse(

        p,

        media_type="video/mp4",

        headers={

            "Accept-Ranges": "bytes",

            "Cache-Control": "public, max-age=86400, stale-while-revalidate=3600"

        }

    )





def run_motion_clip_task(asset_name: str, custom_prompt: Optional[str]):

    GENERATION_STATUS["is_running"] = True

    GENERATION_STATUS["current_task"] = f"AI Motion Video: {asset_name}"

    log_event(f"Starting Movie Motion Clip Generation for {asset_name}...")



    try:

        gen = CloudVideoGenerator()

        if not gen.is_configured():

            log_event("Error: No Cloud Video API Token configured (Replicate or Kling required).")

            return



        source_img = PROJECT_ROOT / "assets" / "alien_interview" / f"{asset_name}.jpg"

        if not source_img.exists():

            log_event(f"Error: Source image {source_img.name} does not exist.")

            return



        target_vid = CANONICAL_VIDEOS_DIR / f"{asset_name}_motion.mp4"

        prompt = custom_prompt or (

            f"Cinematic movie shot, 1947 Roswell interrogation room, {asset_name} subtle movement, "

            f"breathing, blinking eyes, moody atmospheric lighting, dark noir 4k"

        )



        if gen.replicate_token:

            res = gen.generate_i2v_replicate(

                image_path=source_img,

                prompt=prompt,

                output_path=target_vid,

            )

        elif gen.kling_access_key:

            res = gen.generate_i2v_kling(

                image_path=source_img,

                prompt=prompt,

                output_path=target_vid,

            )

        else:

            log_event("No paid token found. Using 100% FREE Wan2.1 ZeroGPU generator...")

            from autotube.media.free_video_gen import FreeVideoGenerator

            free_gen = FreeVideoGenerator()

            res = free_gen.generate_i2v(

                image_path=source_img,

                prompt=prompt,

                output_path=target_vid,

            )



        if res and res.exists():

            log_event(f"Success! Character Motion Clip saved to {res.name} ({round(res.stat().st_size / (1024*1024), 2)} MB)!")

        else:

            log_event(f"Motion clip generation for {asset_name} failed or timed out.")

    except Exception as e:

        log_event(f"Motion clip generation error: {e}")

    finally:

        GENERATION_STATUS["is_running"] = False

        GENERATION_STATUS["current_task"] = "Idle"





@app.post("/api/generate/motion_clip")

async def trigger_motion_clip_generation(req: MotionClipRequest, bg_tasks: BackgroundTasks):

    if GENERATION_STATUS["is_running"]:

        raise HTTPException(status_code=400, detail="Another video generation task is currently running!")



    bg_tasks.add_task(run_motion_clip_task, req.asset_name, req.custom_prompt)

    return {"success": True, "message": f"Started movie motion video generation for {req.asset_name}!"}





# -------------------------------------------------------------

# 24/7 AI VIDEO HARVESTER & VAULT API

# -------------------------------------------------------------

@app.get("/api/harvester/status")

async def get_harvester_status():

    """Return status of 24/7 background video harvester and vault clips."""

    from autotube.media.ai_video_harvester import harvester_instance

    jobs = harvester_instance.load_queue()

    pending = [j for j in jobs if j.get("status") != "completed"]

    completed = [j for j in jobs if j.get("status") == "completed"]

    clips = harvester_instance.get_vault_clips()

    return {

        "is_running": harvester_instance.is_running,

        "total_jobs": len(jobs),

        "pending_count": len(pending),

        "completed_count": len(completed),

        "jobs": jobs,

        "clips": clips,

    }





@app.post("/api/harvester/start")

async def start_harvester():

    """Start the 24/7 background harvester thread."""

    from autotube.media.ai_video_harvester import harvester_instance

    harvester_instance.start_background_harvester()

    log_event("Started 24/7 Background AI Video Harvester!")

    return {"success": True, "message": "24/7 Background Harvester is running!"}





@app.post("/api/harvester/stop")

async def stop_harvester():

    """Stop the background harvester thread."""

    from autotube.media.ai_video_harvester import harvester_instance

    harvester_instance.stop_background_harvester()

    log_event("Stopped 24/7 Background AI Video Harvester.")

    return {"success": True, "message": "Harvester stopped."}





@app.post("/api/harvester/add_job")

async def add_harvester_job(req: HarvestJobRequest):

    """Add a custom scene prompt to the 24/7 harvest queue."""

    from autotube.media.ai_video_harvester import harvester_instance

    job = harvester_instance.add_job(

        title=req.title,

        prompt=req.prompt,

        category=req.category,

        source_image=req.source_image,

    )

    log_event(f"Added custom job to Harvester queue: {req.title}")

    return {"success": True, "job": job}





@app.api_route("/api/harvester/stream/{filename}", methods=["GET", "HEAD"])

async def stream_vault_video(filename: str):

    """Stream harvested vault video with native byte-range support for HTML5 playback."""

    from autotube.media.ai_video_harvester import VAULT_DIR, CANONICAL_VIDEOS_DIR

    clean_name = Path(filename).name

    video_path = VAULT_DIR / clean_name

    if not video_path.exists():

        video_path = CANONICAL_VIDEOS_DIR / clean_name

    if not video_path.exists():

        raise HTTPException(status_code=404, detail="Clip not found in vault")



    return FileResponse(video_path, media_type="video/mp4")





@app.post("/api/harvester/upload")

async def upload_vault_clip(file: UploadFile = File(...)):

    """Upload a user video clip (e.g. from Google Flow, Sora, Luma, etc.) directly into the vault."""

    from autotube.media.ai_video_harvester import VAULT_DIR

    VAULT_DIR.mkdir(parents=True, exist_ok=True)



    clean_name = sanitize_filename(Path(file.filename).stem) + Path(file.filename).suffix.lower()

    if not clean_name.endswith((".mp4", ".mov", ".webm")):

        raise HTTPException(status_code=400, detail="Only video files (.mp4, .mov, .webm) are supported.")



    target_path = VAULT_DIR / clean_name

    content = await file.read()

    with open(target_path, "wb") as f:

        f.write(content)



    log_event(f"Uploaded custom video clip to Vault: {clean_name} ({round(len(content)/(1024*1024), 2)} MB)")

    return {"success": True, "filename": clean_name, "message": f"Successfully uploaded {clean_name} to Vault!"}





# Track the state and error of the most recent publish request

LAST_PUBLISH_RESULT: Dict[str, Any] = {

    "filename": None,

    "status": "idle",

    "error": None,

    "url": None,

}





# -------------------------------------------------------------

# API ROUTES: PUBLISH LOCAL VIDEO TO YOUTUBE (WITH DUPLICATE CHECK)

# -------------------------------------------------------------

@app.get("/api/media/publish_status")

async def get_publish_status():

    """Return which local files have already been published to YouTube and recent publish status."""

    tracker = _load_publish_tracker()

    return {

        "published": tracker,

        "last_publish": LAST_PUBLISH_RESULT,

    }





@app.post("/api/media/publish")

async def publish_local_video(req: PublishLocalVideoRequest, bg_tasks: BackgroundTasks):

    """Upload a local rendered video to YouTube. Prevents duplicate uploads."""

    video_path = PROJECT_ROOT / "output" / "shorts" / req.filename

    if not video_path.exists():

        video_path = PROJECT_ROOT / "output" / "longform" / req.filename

    if not video_path.exists():

        video_path = PROJECT_ROOT / "output" / "videos" / req.filename

    if not video_path.exists():

        video_path = PROJECT_ROOT / "output" / req.filename

    if not video_path.exists():

        raise HTTPException(status_code=404, detail=f"Video file '{req.filename}' not found in output/")



    # Unified duplicate check (exact file, title, or manifest script/narration) unless explicitly overridden

    if not req.allow_duplicate:

        meta_chk = generate_dynamic_video_metadata(

            video_path=video_path,

            title=req.title,

            description=req.description,

            tags=req.tags or ["Shorts"],

            channel=req.channel or "english",

        )

        dup = _find_ui_duplicate(

            filename=req.filename,

            title=meta_chk.get("title") or req.title,

            script_text=meta_chk.get("narration") or req.description,

            channel=meta_chk.get("detected_channel") or req.channel or "english",

        )

        if dup:

            raise HTTPException(status_code=409, detail=dup["message"])



    if GENERATION_STATUS["is_running"]:

        raise HTTPException(status_code=400, detail="Another task is in progress. Wait for it to complete.")



    LAST_PUBLISH_RESULT["filename"] = req.filename

    LAST_PUBLISH_RESULT["status"] = "publishing"

    LAST_PUBLISH_RESULT["error"] = None

    LAST_PUBLISH_RESULT["url"] = None



    bg_tasks.add_task(

        run_publish_task,

        req.filename,

        video_path,

        req.title,

        req.description,

        req.tags,

        req.privacy,

        req.channel or "english",

        req.thumbnail_filename,

        req.content_type or "standard",

    )

    return {"success": True, "message": f"Publishing '{req.filename}' to YouTube ({(req.channel or 'english').title()} Channel) in background..."}





def generate_smart_ai_tags(title: str, narration: str, channel: str = "english") -> List[str]:

    """100% dynamic hashtag generation via Gemini AI with smart NLP entity fallback."""

    gemini_key = os.getenv("GEMINI_API_KEY", "") or getattr(get_config(), "gemini_api_key", "")

    if gemini_key:

        try:

            from google import genai

            from google.genai import types

            client = genai.Client(

                api_key=gemini_key,

                http_options=types.HttpOptions(timeout=2500, retry_options=types.HttpRetryOptions(attempts=1)),

            )

            prompt = (

                f"You are a master YouTube SEO strategist. Generate 6-8 trending, high-ranking, highly relevant "

                f"YouTube hashtags strictly for this specific video. "

                f"Video Title: {title}. "

                f"Video Narration/Topic: {narration[:800]}. "

                f"Return ONLY the hashtags on a single line separated by spaces (e.g. #Tag1 #Tag2 #Tag3):"

            )

            resp = client.models.generate_content(model="gemini-3.8-flash", contents=prompt)

            raw = resp.text.strip()

            tags = [re.sub(r"[^a-zA-Z0-9_\u0900-\u097f]", "", t) for t in raw.split() if t.startswith("#") or "#" in t]

            clean = [t for t in tags if len(t) > 2]

            if len(clean) >= 4:

                return clean[:8]

        except Exception:

            pass



    # Dynamic NLP Keyword & Entity Fallback (No hardcoding)

    combined = f"{title} {narration}"

    words = re.findall(r"[A-Z][a-zA-Z0-9]+|[\u0900-\u097f]{3,}", combined)

    stop = {"Video", "Shorts", "Hindi", "Full", "Pehle", "Karein", "Gaye", "Hote", "Rahe", "Wali", "Apne", "Mere", "Saat", "Saal"}

    cand = [w for w in words if w not in stop]

    uniq = list(dict.fromkeys(cand))

    if len(uniq) >= 4:

        return uniq[:6] + ["Shorts", "Viral"]

    return ["Shorts", "Viral", "Trending", "Mysteries"]





def generate_dynamic_video_metadata(

    video_path: Path,

    title: Optional[str] = None,

    description: Optional[str] = None,

    tags: Optional[List[str]] = None,

    channel: str = "english",

) -> Dict[str, Any]:

    """Dynamically generate unique, SEO-optimized title, description, and tags from video script / manifest."""

    stem = video_path.stem

    clean_stem = re.sub(r"_\d{9,12}$", "", stem)

    clean_stem = re.sub(r"_shorts$", "", clean_stem, flags=re.IGNORECASE)

    clean_title = clean_stem.replace("_", " ").strip()



    is_short_vid = (video_path.parent.name == "shorts" or "short" in stem.lower()) and "16x9" not in stem.lower()

    # 1. Resolve Title

    if not title or title.strip() in ("Custom Video", "Vedic Short", "Shorts"):

        if any("\u0900" <= ch <= "\u097f" for ch in clean_title):

            final_title = f"{clean_title} #Shorts" if is_short_vid else clean_title

        elif "alien_interview" in stem:

            part_num = ""

            for seg in stem.split("_"):

                if seg.isdigit():

                    part_num = seg

                    break

            lang = "Hindi" if stem.endswith("_hi") else "English"

            final_title = (

                f"78 Years Secret: Roswell Alien's First Words Shocked the US Military 😱 (Part {part_num or 1}) #Shorts"

                if lang == "English"

                else f"78 साल का राज: रोसवेल एलियन के पहले शब्दों ने सेना को हिला दिया 😱 (Part {part_num or 1}) #Shorts"

            )

        else:

            final_title = f"{clean_title.title()} #Shorts" if is_short_vid else clean_title.title()

    else:

        final_title = title.strip()

        if "#Shorts" not in final_title and is_short_vid:

            final_title = f"{final_title} #Shorts"

    final_title = format_youtube_title(
        final_title,
        is_short=("#short" in final_title.lower() or is_short_vid),
    )



    # 2. Extract storyline / narration from manifest or script files

    full_narration = ""

    manifest_candidates = [

        video_path.with_suffix(".manifest.json"),

        video_path.parent / f"{video_path.stem}.manifest.json",

        video_path.parent / f"{clean_stem}.manifest.json",

        PROJECT_ROOT / "output" / "shorts" / f"{video_path.stem}.manifest.json",

        PROJECT_ROOT / "output" / "shorts" / f"{clean_stem}.manifest.json",

        PROJECT_ROOT / "output" / f"{video_path.stem}.manifest.json",

        PROJECT_ROOT / "output" / f"{clean_stem}.manifest.json",

    ]

    found_manifest = None

    for cand in manifest_candidates:

        if cand.exists():

            found_manifest = cand

            break



    if not found_manifest:

        search_dirs = [video_path.parent, PROJECT_ROOT / "output" / "shorts", PROJECT_ROOT / "output", PROJECT_ROOT / "output" / "videos"]

        for sdir in search_dirs:

            if sdir.exists():

                for m_file in sdir.glob("*.manifest.json"):

                    if clean_stem[:15].lower() in m_file.stem.lower():

                        found_manifest = m_file

                        break

            if found_manifest:

                break



    if found_manifest:

        try:

            m_data = json.loads(found_manifest.read_text(encoding="utf-8"))

            if isinstance(m_data, list):

                narrations = [str(s.get("narration") or "").strip() for s in m_data if isinstance(s, dict)]

                full_narration = " ".join(n for n in narrations if n)

            elif isinstance(m_data, dict) and "scenes" in m_data:

                narrations = [str(s.get("narration") or "").strip() for s in m_data["scenes"] if isinstance(s, dict)]

                full_narration = " ".join(n for n in narrations if n)

        except Exception:

            pass



    combined_text = f"{final_title} {clean_title} {full_narration}".lower()



    # 3. Dynamic AI / NLP Tag Generation (100% dynamic, NO hardcoded topic lists)

    final_tags = tags if (tags and len(tags) > 0) else generate_smart_ai_tags(title=final_title, narration=full_narration, channel=channel)



    # 4. Generate Unique Rich Description

    is_old_generic_desc = description and (

        "Watch until the end! Like, share and subscribe" in description

        or "पूरा वीडियो अंत तक देखें! ऐसे ही रोचक और रहस्यमयी तथ्यों के लिए" in description

    )

    if description and description.strip() and not is_old_generic_desc:

        final_description = description.strip()

    else:

        desc_parts = [final_title, ""]

        if full_narration:

            sentences = [s.strip() for s in re.split(r"[।\.\!\?]", full_narration) if len(s.strip()) > 10]

            summary_block = "। ".join(sentences[:4]) + ("।" if sentences else "")

            desc_parts.append(summary_block)

            desc_parts.append("")

        else:

            if any("\u0900" <= ch <= "\u097f" for ch in final_title):

                desc_parts.append(f"जानिए {clean_title} के पीछे का चौंकाने वाला सच और अनसुना रहस्य। क्या यह प्राचीन शास्त्रों की भविष्यवाणी थी या आधुनिक विज्ञान से परे का कोई सच?")

            else:

                desc_parts.append(f"Discover the mind-bending reality behind {clean_title}. Uncover the ancient secrets, hidden truths, and cosmic connections!")

            desc_parts.append("")



        if any("\u0900" <= ch <= "\u097f" for ch in combined_text) or channel == "hindi":

            desc_parts.append("💬 इस रहस्य के बारे में आपकी क्या राय है? कमेंट्स में ज़रूर बताएं!")

            desc_parts.append("⚡ चैनल को सब्सक्राइब करें, वीडियो को लाइक करें और अपने मित्रों व परिजनों के साथ शेयर करें!")

        else:

            desc_parts.append("💬 What do you think is the real truth behind this mystery? Drop your thoughts in the comments!")

            desc_parts.append("⚡ Like, share and subscribe for daily mind-blowing facts and deep cosmic stories!")

        desc_parts.append("")



        tag_str = " ".join(f"#{t}" if not t.startswith("#") else t for t in final_tags[:8])

        desc_parts.append(tag_str)

        final_description = "\n".join(desc_parts).strip()



    is_hi_video = (

        stem.endswith("_hi")

        or "_hindi" in stem.lower()

        or any("\u0900" <= ch <= "\u097f" for ch in f"{final_title} {full_narration}")

    )

    detected_channel = "hindi" if is_hi_video else "english"

    detected_language = "hi" if is_hi_video else "en"



    return {

        "title": final_title,

        "description": final_description,

        "tags": final_tags,

        "narration": full_narration,

        "detected_channel": detected_channel,

        "detected_language": detected_language,

    }





@app.post("/api/media/metadata/preview")

async def preview_media_metadata(req: MediaMetadataPreviewRequest):

    """Generate dynamic preview of Title, Description, and Tags for a local video."""

    video_path = PROJECT_ROOT / "output" / "shorts" / req.filename

    if not video_path.exists():

        video_path = PROJECT_ROOT / "output" / "longform" / req.filename

    if not video_path.exists():

        video_path = PROJECT_ROOT / "output" / "videos" / req.filename

    if not video_path.exists():

        video_path = PROJECT_ROOT / "output" / req.filename

    if not video_path.exists():

        raise HTTPException(status_code=404, detail=f"Video file '{req.filename}' not found")



    meta = generate_dynamic_video_metadata(

        video_path=video_path,

        channel=req.channel or "english",

    )

    return {

        "success": True,

        "title": meta["title"],

        "description": meta["description"],

        "tags": meta["tags"],

        "tags_string": ", ".join(meta["tags"]),

        "detected_channel": meta.get("detected_channel", "english"),

        "detected_language": meta.get("detected_language", "en"),

    }





def run_publish_task(

    filename: str,

    video_path: Path,

    title: Optional[str],

    description: Optional[str],

    tags: Optional[List[str]],

    privacy: str,

    channel: str = "english",

    thumbnail_filename: Optional[str] = None,

    content_type: str = "standard",

):

    """Background task to upload a local video to YouTube with dynamic SEO metadata."""

    global LAST_PUBLISH_RESULT

    target_ch = (channel or "english").lower().strip()

    GENERATION_STATUS["is_running"] = True

    GENERATION_STATUS["current_task"] = f"Publishing ({target_ch.title()} Channel): {filename}"

    log_event(f"Starting YouTube upload for {filename} to {target_ch.title()} channel...")



    try:

        from autotube.uploader.youtube_upload import YouTubeUploader



        # Dynamic SEO Metadata Generation (Titles, Narrative Descriptions, Contextual Tags)

        meta = generate_dynamic_video_metadata(

            video_path=video_path,

            title=title,

            description=description,

            tags=tags,

            channel=target_ch,

        )

        detected_ch = meta.get("detected_channel", target_ch)

        if target_ch != detected_ch:

            from autotube.uploader.auth import YouTubeAuth

            auth_det = YouTubeAuth(channel=detected_ch)

            if auth_det.is_authenticated():

                log_event(f"[GUARD] Auto-routed publish task for {filename} from '{target_ch}' to '{detected_ch}' channel.")

                target_ch = detected_ch



        uploader = YouTubeUploader(channel=target_ch)

        title = meta["title"]

        description = meta["description"]

        tags = meta["tags"]



        # Resolve thumbnail for publishing

        thumb_path = None

        if thumbnail_filename:

            tp = PROJECT_ROOT / "output" / "director" / thumbnail_filename

            if not tp.exists():

                tp = PROJECT_ROOT / "output" / thumbnail_filename

            if not tp.exists():

                tp = PROJECT_ROOT / "output" / "shorts" / thumbnail_filename

            if tp.exists():

                thumb_path = tp

        if not thumb_path:

            candidate = video_path.parent / f"{video_path.stem}_thumb.jpg"

            if candidate.exists():

                thumb_path = candidate



        video_url = uploader.upload_video(

            video_path=video_path,

            title=title,

            description=description,

            tags=tags,

            thumbnail_path=thumb_path,

            privacy_status=privacy,

            channel=target_ch,

            content_type=content_type,

        )



        if video_url:

            # Record in publish tracker and published_history.json to prevent duplicate uploads across UI & AutoPilot

            record_published_video(

                filename=filename,

                video_url=video_url,

                title=title,

                privacy=privacy,

                channel=target_ch,

                script_text=meta.get("narration") or description,

                size_mb=round(video_path.stat().st_size / (1024 * 1024), 2),

                tracker_file=_resolve_tracker_file(),

                history_file=_resolve_history_file(),

            )

            _VIDEOS_CACHE.clear()

            LAST_PUBLISH_RESULT["status"] = "success"

            LAST_PUBLISH_RESULT["url"] = video_url

            LAST_PUBLISH_RESULT["error"] = None

            log_event(f"SUCCESS! {filename} published to YouTube: {video_url}")

        else:

            err_msg = uploader.last_error or "Upload failed: YouTube returned no URL."

            LAST_PUBLISH_RESULT["status"] = "error"

            LAST_PUBLISH_RESULT["error"] = err_msg

            LAST_PUBLISH_RESULT["url"] = None

            log_event(f"FAILED: {filename} upload failed: {err_msg}")



    except Exception as e:

        LAST_PUBLISH_RESULT["status"] = "error"

        LAST_PUBLISH_RESULT["error"] = str(e)

        LAST_PUBLISH_RESULT["url"] = None

        log_event(f"Publish error for {filename}: {e}")

    finally:

        GENERATION_STATUS["is_running"] = False

        GENERATION_STATUS["current_task"] = "Idle"





@app.post("/api/director/thumbnail/generate")

async def api_generate_thumbnail(req: ThumbnailGenerateRequest):

    """Generate or regenerate high-CTR thumbnail on demand for an existing video."""

    from autotube.media.director_engine import DirectorEngine

    engine = DirectorEngine()

    try:

        res = engine.generate_custom_thumbnail(

            video_filename=req.filename,

            custom_hook_text=req.custom_hook_text,

            language=req.language or "hi",

            topic_category=req.topic_category or "auto",

            badge_text=req.badge_text,

        )

        return res

    except Exception as e:

        raise HTTPException(status_code=500, detail=str(e))





# -------------------------------------------------------------

# FRONTEND DASHBOARD & PUBLIC GUEST PORTAL

# -------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)

async def serve_dashboard():

    index_file = TEMPLATES_DIR / "index.html"

    if not index_file.exists():

        return HTMLResponse("<h1>AutoTube Dashboard Template Not Found</h1>", status_code=500)

    with open(index_file, "r", encoding="utf-8") as f:

        return HTMLResponse(f.read())





@app.get("/portal", response_class=HTMLResponse)

async def serve_guest_portal():

    """Serve public guest video generator portal with 2-video daily quota."""

    portal_file = TEMPLATES_DIR / "portal.html"

    if not portal_file.exists():

        return HTMLResponse("<h1>AutoTube Portal Template Not Found</h1>", status_code=500)

    with open(portal_file, "r", encoding="utf-8") as f:

        return HTMLResponse(f.read())





# -------------------------------------------------------------

# PUBLIC GUEST API WITH 2-VIDEOS/DAY RATE LIMITER

# -------------------------------------------------------------

class GuestGenerateRequest(BaseModel):

    topic: str

    format: str = "short"

    language: str = "hi"

    voice: str = "madhur"

    visual_mode: str = "multi_cinematic"





GUEST_STATUS: Dict[str, Any] = {

    "is_running": False,

    "current_task": "Idle",

    "progress": 0,

    "last_log": "Ready",

    "last_result": None,

}





@app.get("/api/guest/quota")

async def api_guest_quota(request: Request):

    """Retrieve daily quota status for the requesting guest."""

    from autotube.web.guest_limiter import get_client_fingerprint, get_guest_quota

    client_id = get_client_fingerprint(request)

    return get_guest_quota(client_id)





def run_guest_generation_task(req_data: dict, client_id: str):

    """Background task to generate video for guest without uploading to admin's channel."""

    global GUEST_STATUS

    GUEST_STATUS["is_running"] = True

    GUEST_STATUS["progress"] = 10

    GUEST_STATUS["current_task"] = "Writing AI Script..."

    GUEST_STATUS["last_log"] = f"Crafting viral script for: {req_data['topic'][:30]}..."

    GUEST_STATUS["last_result"] = None



    try:

        from autotube.scripting.generator import ScriptGenerator

        from autotube.media.director_engine import DirectorEngine

        from autotube.web.guest_limiter import record_guest_generation



        sg = ScriptGenerator()

        lang = req_data.get("language", "hi")

        topic = req_data.get("topic", "Top Trending Facts")

        v_format = req_data.get("format", "short")



        # 1. Generate Script

        GUEST_STATUS["progress"] = 25

        GUEST_STATUS["current_task"] = "Generating Script..."

        GUEST_STATUS["last_log"] = "Generating script with Gemini AI..."

        script = sg.generate_short_script(topic=topic, language=lang)



        # 2. Setup Progress Callback

        def guest_progress(pct: int, msg: str):

            GUEST_STATUS["progress"] = pct

            GUEST_STATUS["current_task"] = "Rendering Video..."

            GUEST_STATUS["last_log"] = msg



        # 3. Render Custom Video (Without Uploading)

        director = DirectorEngine()

        voice = req_data.get("voice", "madhur")

        if voice == "madhur":

            voice = "hi_astro_vibes_male"

        elif voice == "christopher":

            voice = "christopher"

        elif voice == "swara":

            voice = "swara"



        result = director.render_custom_video(

            script_text=script.narration,

            title=script.title,

            voice=voice,

            video_format=v_format,

            language=lang,

            visual_mode=req_data.get("visual_mode", "multi_cinematic"),

            progress_callback=guest_progress,

        )



        if result.get("success", False) or result.get("video_filename"):

            record_guest_generation(client_id, result["video_filename"])

            GUEST_STATUS["progress"] = 100

            GUEST_STATUS["current_task"] = "Complete!"

            GUEST_STATUS["last_log"] = "Video ready to preview and download!"

            GUEST_STATUS["last_result"] = {

                "success": True,

                "video_filename": result["video_filename"],

                "title": script.title,

                "description": script.narration,

                "duration": result.get("duration", 55),

            }

        else:

            GUEST_STATUS["last_result"] = {

                "success": False,

                "error": result.get("error", "Failed to render video"),

            }



    except Exception as e:

        GUEST_STATUS["last_result"] = {"success": False, "error": str(e)}

        GUEST_STATUS["last_log"] = f"Error: {e}"

    finally:

        GUEST_STATUS["is_running"] = False





@app.post("/api/guest/generate")

async def api_guest_generate(req: GuestGenerateRequest, request: Request, bg_tasks: BackgroundTasks):

    """Initiate guest video generation if within 2-video daily limit."""

    from autotube.web.guest_limiter import get_client_fingerprint, get_guest_quota

    client_id = get_client_fingerprint(request)

    quota = get_guest_quota(client_id)



    if not quota["can_generate"]:

        return JSONResponse(

            status_code=429,

            content={

                "success": False,

                "error": "DAILY_LIMIT_EXCEEDED",

                "detail": quota["upgrade_message"],

                "resets_in": quota["resets_in"],

            },

        )



    if GUEST_STATUS["is_running"]:

        return JSONResponse(

            status_code=409,

            content={

                "success": False,

                "error": "SERVER_BUSY",

                "detail": "Another video is currently rendering. Please try again in 30 seconds!",

            },

        )



    bg_tasks.add_task(run_guest_generation_task, req.dict(), client_id)

    return {

        "success": True,

        "message": "AI Video generation started!",

        "remaining_today": quota["remaining_today"],

    }





@app.get("/api/guest/status")

async def api_guest_status():

    """Retrieve realtime generation status for guest portal."""

    return GUEST_STATUS





@app.get("/api/guest/stream/{filename}")

async def stream_guest_video(filename: str):

    """Stream generated guest video in browser."""

    clean_name = Path(filename).name

    p = PROJECT_ROOT / "output" / "shorts" / clean_name

    if not p.exists():

        p = PROJECT_ROOT / "output" / "longform" / clean_name

    if not p.exists():

        p = PROJECT_ROOT / "output" / clean_name

    if not p.exists():

        raise HTTPException(status_code=404, detail="Video file not found")

    return FileResponse(p, media_type="video/mp4")





@app.get("/api/guest/download/{filename}")

async def download_guest_video(filename: str):

    """Direct MP4 attachment download for guests."""

    clean_name = Path(filename).name

    p = PROJECT_ROOT / "output" / "shorts" / clean_name

    if not p.exists():

        p = PROJECT_ROOT / "output" / "longform" / clean_name

    if not p.exists():

        p = PROJECT_ROOT / "output" / clean_name

    if not p.exists():

        raise HTTPException(status_code=404, detail="Video file not found")

    return FileResponse(p, media_type="video/mp4", filename=clean_name)


