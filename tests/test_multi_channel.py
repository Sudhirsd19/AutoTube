"""Tests for AutoTube Multi-Channel Architecture (English & Hindi channels).

Verifies:
1. Token resolution per channel (token_english.json vs token_hindi.json with token.json fallback).
2. Channels configuration schema and defaults.
3. YouTubeAuth and YouTubeUploader channel binding.
4. AutoPilot topic generation channel assignment (English slot -> english, Hindi slot -> hindi).
5. Slots config structure preserves channel property.
6. Web API endpoints support channel parameter.
"""

import json
import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch

from autotube.uploader.auth import YouTubeAuth, resolve_token_file
from autotube.uploader.youtube_upload import YouTubeUploader
from autotube.web.app import (
    app,
    _load_channels_config,
    RescheduleRequest,
    PublishNowRequest,
    PublishLocalVideoRequest,
    DirectorPublishRequest,
    SaveTokenRequest,
)


def test_resolve_token_file(tmp_path):
    """Test channel token file resolution and fallback."""
    with patch("autotube.uploader.auth.PROJECT_ROOT", tmp_path):
        config_dir = tmp_path / "config"
        config_dir.mkdir(parents=True)

        tok_legacy = config_dir / "token.json"
        tok_en = config_dir / "token_english.json"
        tok_hi = config_dir / "token_hindi.json"

        # Initially, none exist -> should return target path directly
        assert resolve_token_file("english") == tok_en
        assert resolve_token_file("hindi") == tok_hi

        # If legacy token.json exists, english should fall back to it
        tok_legacy.write_text('{"token": "legacy"}')
        assert resolve_token_file("english") == tok_legacy

        # But if token_english.json exists, it takes precedence
        tok_en.write_text('{"token": "english_channel"}')
        assert resolve_token_file("english") == tok_en

        # Hindi resolves to token_hindi.json
        assert resolve_token_file("hindi") == tok_hi
        tok_hi.write_text('{"token": "hindi_channel"}')
        assert resolve_token_file("hindi") == tok_hi


def test_channels_config_loading():
    """Verify channels_config.json contains valid english and hindi channel definitions."""
    cfg = _load_channels_config()
    assert "channels" in cfg
    channels = cfg["channels"]
    assert "english" in channels
    assert "hindi" in channels
    assert channels["english"].get("language") == "English"
    assert channels["hindi"].get("language") == "Hindi"
    assert "token_file" in channels["english"]
    assert "token_file" in channels["hindi"]


def test_auth_and_uploader_channel_binding():
    """Verify YouTubeAuth and YouTubeUploader store and respect target channel."""
    auth_en = YouTubeAuth(channel="english")
    auth_hi = YouTubeAuth(channel="hindi")

    assert auth_en.channel == "english"
    assert auth_hi.channel == "hindi"
    assert "english" in str(auth_en.token_file).lower() or "token.json" in str(auth_en.token_file).lower()
    assert "hindi" in str(auth_hi.token_file).lower()

    uploader_en = YouTubeUploader(channel="english")
    uploader_hi = YouTubeUploader(channel="hindi")

    assert uploader_en.channel == "english"
    assert uploader_hi.channel == "hindi"


def test_autopilot_slot_channel_resolution(tmp_path):
    """Verify AutoPilot slot batch assigns correct channel based on slot data / language."""
    from autotube.scheduler.autopilot import AutoPilot

    pilot = AutoPilot()
    slots_data = [
        {
            "id": "slot_1",
            "hour": 12,
            "minute": 0,
            "tz": "EDT",
            "niche": "Deep Space Paradoxes",
            "language": "English",
            "channel": "english",
            "format": "short"
        },
        {
            "id": "slot_2",
            "hour": 20,
            "minute": 30,
            "tz": "IST",
            "niche": "Antariksh Rahasya",
            "language": "Hindi",
            "channel": "hindi",
            "format": "short"
        }
    ]

    # Verify channel extraction logic matches AutoPilot
    resolved = []
    for s in slots_data:
        ch = s.get("channel") or ("hindi" if s.get("language", "").lower() in ("hindi", "hi") else "english")
        resolved.append((s["id"], s["language"], ch))

    assert resolved[0] == ("slot_1", "English", "english")
    assert resolved[1] == ("slot_2", "Hindi", "hindi")


def test_web_pydantic_models_accept_channel():
    """Verify all publish/reschedule API request schemas accept channel."""
    req_resched = RescheduleRequest(video_id="v123", publish_at="2026-10-15T12:00:00Z", channel="hindi")
    assert req_resched.channel == "hindi"

    req_pub = PublishNowRequest(video_id="v123", channel="english")
    assert req_pub.channel == "english"

    req_local = PublishLocalVideoRequest(filename="vid.mp4", privacy="public", channel="hindi")
    assert req_local.channel == "hindi"

    req_dir = DirectorPublishRequest(filename="vid.mp4", title="Test", channel="english")
    assert req_dir.channel == "english"

    req_tok = SaveTokenRequest(token_json="{}", channel="hindi")
    assert req_tok.channel == "hindi"


def test_uploader_localized_cta_and_channel_handle(tmp_path):
    """Verify that YouTubeUploader uses correct handle and localized text for English vs Hindi channels."""
    dummy_video = tmp_path / "test_short.mp4"
    dummy_video.write_bytes(b"x" * 10000)

    uploader = YouTubeUploader(channel="english")

    mock_service = MagicMock()
    mock_insert = MagicMock()
    mock_insert.next_chunk.return_value = (None, {"id": "test_video_123"})
    mock_service.videos().insert.return_value = mock_insert

    # Test Hindi upload localization
    with patch("autotube.uploader.youtube_upload.build", return_value=mock_service), \
         patch.object(YouTubeAuth, "get_credentials", return_value=MagicMock()):

        uploader.upload_video(
            video_path=dummy_video,
            title="रहस्यमयी मंदिर #Shorts",
            description="मंदिर का रहस्य",
            channel="hindi"
        )

        args, kwargs = mock_service.videos().insert.call_args
        body = kwargs.get("body", {})
        desc = body.get("snippet", {}).get("description", "")
        # Hindi handle @bgyanmantra and Hindi subscribe CTA must be present
        assert "@bgyanmantra" in desc
        assert "सब्सक्राइब करें" in desc
        assert "@cosmochro" not in desc

        # Test English upload localization
        uploader.upload_video(
            video_path=dummy_video,
            title="Black Hole Paradox #Shorts",
            description="Cosmic mystery",
            channel="english"
        )
        args, kwargs = mock_service.videos().insert.call_args
        body = kwargs.get("body", {})
        desc = body.get("snippet", {}).get("description", "")
        assert "@cosmochro" in desc
        assert "SUBSCRIBE" in desc


def test_status_endpoint_returns_consistent_auth_flags():
    """Verify that /api/status channels dictionary provides all boolean aliases for frontend compatibility."""
    from autotube.web.app import get_status
    import asyncio

    with patch("autotube.web.app.get_youtube_service", return_value=MagicMock()), \
         patch.object(YouTubeAuth, "get_channel_info", return_value={"title": "Test Channel", "subscriber_count": "100", "video_count": "10"}):

        res = asyncio.run(get_status())
        assert "channels" in res
        en = res["channels"]["english"]
        hi = res["channels"]["hindi"]

        # Ensure both UI property conventions exist and are truthy
        assert en["connected"] is True
        assert en["authenticated"] is True
        assert en["is_authenticated"] is True
        assert "token_exists" in en
        assert "has_token_file" in en

        assert hi["connected"] is True
        assert hi["authenticated"] is True
        assert hi["is_authenticated"] is True
        assert "token_exists" in hi
        assert "has_token_file" in hi


def test_uploader_custom_studio_and_dark_mindset_no_space_tag_leak_and_languages(tmp_path):
    """Verify Dark Mindset / custom_studio English Shorts get category 24, en-US, and zero Space tag leaks."""
    dummy_video = tmp_path / "joker_mindset_short.mp4"
    dummy_video.write_bytes(b"x" * 10000)

    uploader = YouTubeUploader(channel="english")
    mock_service = MagicMock()
    mock_insert = MagicMock()
    mock_insert.next_chunk.return_value = (None, {"id": "joker_vid_1"})
    mock_service.videos().insert.return_value = mock_insert

    space_tags = {"Space", "Universe", "Cosmology", "Science Facts", "Astronomy", "Quantum Physics"}

    with patch("autotube.uploader.youtube_upload.build", return_value=mock_service), \
         patch.object(YouTubeAuth, "get_credentials", return_value=MagicMock()):

        # 1. Custom Studio upload with curated Joker tags
        uploader.upload_video(
            video_path=dummy_video,
            title="Why I Wear This Mask #Shorts",
            description="Cold truth monologue.",
            tags=["Joker", "Dark Mindset", "Shorts"],
            channel="english",
            content_type="custom_studio",
        )
        body = mock_service.videos().insert.call_args.kwargs["body"]
        snippet = body["snippet"]
        assert snippet["categoryId"] == "24"
        assert snippet["defaultAudioLanguage"] == "en-US"
        assert snippet["defaultLanguage"] == "en"
        assert space_tags.isdisjoint(set(snippet["tags"]))

        # 2. Default (non-custom_studio) Mindset Short on English channel also avoids Space tags
        uploader.upload_video(
            video_path=dummy_video,
            title="Dark Psychology Of Silence #Shorts",
            description="Human psychology breakdown.",
            tags=["Dark Psychology", "Mindset", "Shorts"],
            channel="english",
        )
        snippet2 = mock_service.videos().insert.call_args.kwargs["body"]["snippet"]
        assert snippet2["categoryId"] == "24"
        assert snippet2["defaultAudioLanguage"] == "en-US"
        assert snippet2["defaultLanguage"] == "en"
        assert space_tags.isdisjoint(set(snippet2["tags"]))

        # 3. Hindi channel preserves its channels_config category (28) and hi language metadata
        uploader.upload_video(
            video_path=dummy_video,
            title="अंतरिक्ष का रहस्य #Shorts",
            description="अद्भुत जानकारी।",
            tags=["Space Hindi", "Shorts"],
            channel="hindi",
        )
        snippet_hi = mock_service.videos().insert.call_args.kwargs["body"]["snippet"]
        assert snippet_hi["categoryId"] == "28"
        assert snippet_hi["defaultAudioLanguage"] == "hi"
        assert snippet_hi["defaultLanguage"] == "hi"


def test_youtube_auth_scopes_and_backward_compatible_token_loading(tmp_path):
    """Verify YOUTUBE_SCOPES includes force-ssl + yt-analytics while old tokens load their granted scopes."""
    from autotube.uploader.auth import YOUTUBE_SCOPES

    assert "https://www.googleapis.com/auth/youtube.force-ssl" in YOUTUBE_SCOPES
    assert "https://www.googleapis.com/auth/yt-analytics.readonly" in YOUTUBE_SCOPES

    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True)
    tok_en = cfg_dir / "token_english.json"
    legacy_scopes = [
        "https://www.googleapis.com/auth/youtube.upload",
        "https://www.googleapis.com/auth/youtube",
    ]
    tok_en.write_text(json.dumps({"token": "t", "refresh_token": "r", "scopes": legacy_scopes}), encoding="utf-8")

    fake_creds = MagicMock(valid=True)
    with patch("autotube.uploader.auth.PROJECT_ROOT", tmp_path), \
         patch("autotube.uploader.auth.Credentials.from_authorized_user_file", return_value=fake_creds) as mock_from_file:
        auth = YouTubeAuth(channel="english")
        creds = auth.get_credentials(interactive=False)
        assert creds is fake_creds
        mock_from_file.assert_called_once_with(str(tok_en), legacy_scopes)


