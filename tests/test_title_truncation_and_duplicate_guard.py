"""Regression tests for title truncation fixes and UI/API duplicate publish guards."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from autotube.config import PROJECT_ROOT
from autotube.media.replica_pipeline import ShortReplicaPipeline
from autotube.uploader.auth import YouTubeAuth
from autotube.uploader.youtube_upload import YouTubeUploader
from autotube.utils.duplicate_guard import (
    canonicalize_video_url,
    find_duplicate_publish,
    record_published_video,
)
from autotube.utils.title_utils import format_youtube_title, truncate_at_word_boundary
from autotube.video.noir_shorts_renderer import generate_noir_seo_metadata
import autotube.web.app as web_app_mod
from autotube.web.app import app


def test_word_boundary_title_preserves_full_sentence_and_shorts_tag():
    """Titles under 100 chars are never chopped at 50/55 chars; >100 chars break cleanly at word boundary."""
    full_73 = "Im Not Perfect But At Least I Dont Pretend To Be Someone I'm Not"
    out = format_youtube_title(full_73, is_short=True)
    assert out == f"{full_73} #Shorts"
    assert len(out) <= 100

    # Broken trailing #Shor fragment is repaired cleanly without slicing words
    broken = "The world may give me a thousand reasons to give up, but I will keep going #Shor"
    repaired = format_youtube_title(broken, is_short=True)
    assert repaired.endswith("#Shorts")
    assert "#Shor " not in repaired
    assert "keep going #Shorts" in repaired
    assert len(repaired) <= 100

    # Over-100-char title never cuts mid-word and always preserves #Shorts
    long_title = (
        "The world may give me a thousand reasons to give up, "
        "but loyalty to your own discipline is the only thing that builds true power"
    )
    clipped = format_youtube_title(long_title, is_short=True)
    assert len(clipped) <= 100
    assert clipped.endswith(" #Shorts")
    body = clipped[: -len(" #Shorts")]
    assert long_title.startswith(body)
    # Next char in source after body must be space (meaning no mid-word cut)
    assert long_title[len(body)].isspace()

    # Long-form preserves full title up to 100 chars without adding #Shorts
    lf = truncate_at_word_boundary("7 Harsh Lessons Time Teaches You Alone | Joker's Dark Philosophy", 100)
    assert lf == "7 Harsh Lessons Time Teaches You Alone | Joker's Dark Philosophy"


def test_replica_and_noir_seo_do_not_truncate_at_55_chars(monkeypatch):
    """ShortReplicaPipeline._make_clean_title & generate_noir_seo_metadata preserve 60-85 char titles."""
    src_72 = "The world may give me a thousand reasons to give up, but I stay silent"
    cleaned = ShortReplicaPipeline._make_clean_title("", f"102 shares | {src_72} #shorts")
    assert cleaned == src_72

    monkeypatch.setenv("GEMINI_API_KEY", "")
    with patch("autotube.config.get_config", return_value=SimpleNamespace(gemini_api_key="")):
        seo = generate_noir_seo_metadata(
            title="",
            transcript="",
            source_title=f"{src_72} #shorts",
            preserve_user_title=False,
        )
    assert seo["title"] == f"{src_72} #Shorts"
    assert len(seo["title"]) <= 100


def test_uploader_never_chops_shorts_tag_at_100_chars(tmp_path):
    """YouTubeUploader formats >100 char titles at word boundary while keeping #Shorts intact."""
    dummy_video = tmp_path / "test_long_title_short.mp4"
    dummy_video.write_bytes(b"x" * 5000)

    uploader = YouTubeUploader(channel="english")
    mock_service = MagicMock()
    mock_insert = MagicMock()
    mock_insert.next_chunk.return_value = (None, {"id": "vid_999"})
    mock_service.videos().insert.return_value = mock_insert

    overlong_title = (
        "The Most Painful Thing Is Knowing Someone Remembers Everything You Built Together "
        "And Still Pretends You Were Never There #Shorts"
    )
    with patch("autotube.uploader.youtube_upload.build", return_value=mock_service), \
         patch.object(YouTubeAuth, "get_credentials", return_value=MagicMock()), \
         patch.object(YouTubeAuth, "verify_channel_identity", return_value=(True, "OK")):
        uploader.upload_video(
            video_path=dummy_video,
            title=overlong_title,
            description="Test desc",
            channel="english",
            content_type="custom_studio",
        )

    sent_title = mock_service.videos().insert.call_args.kwargs["body"]["snippet"]["title"]
    assert len(sent_title) <= 100
    assert sent_title.endswith(" #Shorts")


def test_duplicate_guard_catches_url_script_truncated_title_and_history(tmp_path):
    """duplicate_guard blocks duplicate reference URLs, identical scripts, truncated titles, and history topics."""
    tracker = tmp_path / "local_publish_tracker.json"
    history = tmp_path / "published_history.json"
    history.write_text(json.dumps({"topics": ["Silence Reveals Everything"], "video_ids": []}), encoding="utf-8")

    record_published_video(
        filename="first_render_111.mp4",
        video_url="https://youtu.be/abcXYZ123",
        title="The Most Painful Thing Is Knowing Someone Remembers Everything #Shorts",
        privacy="public",
        channel="english",
        reference_url="https://www.youtube.com/shorts/origRef99?si=tracking123",
        script_text="Most people talk too much when they feel weak. True power stays silent.",
        tracker_file=tracker,
        history_file=history,
    )

    assert canonicalize_video_url("https://youtu.be/origRef99") == "yt:origRef99"

    # 1. Different filename, same reference URL with different query/domain form -> caught!
    dup_url = find_duplicate_publish(
        filename="second_render_222.mp4",
        title="Brand New Title #Shorts",
        reference_url="https://youtu.be/origRef99?feature=share",
        channel="english",
        tracker_file=tracker,
        history_file=history,
    )
    assert dup_url and dup_url["reason"] == "same_reference_url"

    # 2. Different filename & title, same script -> caught!
    dup_script = find_duplicate_publish(
        filename="second_render_222.mp4",
        title="Another Title #Shorts",
        script_text="[high] Most people talk too much when they feel weak! [/high] True power stays silent.",
        channel="english",
        tracker_file=tracker,
        history_file=history,
    )
    assert dup_script and dup_script["reason"] == "same_script"

    # 3. Truncated title variant -> caught!
    dup_trunc = find_duplicate_publish(
        filename="second_render_222.mp4",
        title="The Most Painful Thing Is Knowing Someone Remembers Eve Shor #Shorts",
        channel="english",
        tracker_file=tracker,
        history_file=history,
    )
    assert dup_trunc and dup_trunc["reason"] == "same_title"

    # 4. Topic in published_history.json -> caught!
    dup_hist = find_duplicate_publish(
        filename="third_render_333.mp4",
        title="Silence Reveals Everything #Shorts",
        channel="english",
        tracker_file=tracker,
        history_file=history,
    )
    assert dup_hist and dup_hist["reason"] == "similar_topic"

    # 5. Unrelated fresh topic -> allowed!
    clean = find_duplicate_publish(
        filename="fresh_render_444.mp4",
        title="Why Calm Discipline Always Outlasts Loud Ego #Shorts",
        script_text="Discipline compounds quietly every single day when nobody is watching.",
        reference_url="https://www.youtube.com/shorts/brandNewId77",
        channel="english",
        tracker_file=tracker,
        history_file=history,
    )
    assert clean is None


def test_web_api_and_ui_prevent_duplicate_push_and_truncation(tmp_path, monkeypatch):
    """Web endpoints (/api/director/check_duplicate, render, publish, media/publish) block duplicates unless overridden."""
    monkeypatch.setattr(web_app_mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(web_app_mod, "PUBLISH_TRACKER_FILE", tmp_path / "config" / "local_publish_tracker.json")
    monkeypatch.setattr(web_app_mod, "PUBLISHED_HISTORY_FILE", tmp_path / "config" / "published_history.json")
    monkeypatch.setattr(web_app_mod, "LAST_DIRECTOR_RESULT", {})
    web_app_mod._VIDEOS_CACHE.clear()

    shorts_dir = tmp_path / "output" / "shorts"
    shorts_dir.mkdir(parents=True, exist_ok=True)
    vid1 = shorts_dir / "noir_test_1.mp4"
    vid2 = shorts_dir / "noir_test_2.mp4"
    vid1.write_bytes(b"video1" * 100)
    vid2.write_bytes(b"video2" * 100)

    client = TestClient(app)

    # 1. First publish succeeds and records tracker + published_history
    with patch("autotube.uploader.youtube_upload.YouTubeUploader.upload_video", return_value="https://youtu.be/pubOne111"):
        r1 = client.post(
            "/api/director/publish",
            json={
                "filename": "noir_test_1.mp4",
                "title": "Never Explain Your Growth To Fake Friends #Shorts",
                "description": "Cold truth.",
                "tags": ["Shorts", "Mindset"],
                "privacy": "public",
                "channel": "english",
                "reference_url": "https://www.youtube.com/shorts/refLinkOne?si=abc",
                "script_text": "Never explain your silence to people committed to misunderstanding your growth.",
            },
        )
    assert r1.status_code == 200
    assert r1.json()["url"] == "https://youtu.be/pubOne111"

    # 2. Check duplicate endpoint reports match on same reference URL / same title
    r_chk = client.post(
        "/api/director/check_duplicate",
        json={"replica_url": "https://youtu.be/refLinkOne", "channel": "english"},
    )
    assert r_chk.status_code == 200
    assert r_chk.json()["is_duplicate"] is True
    assert r_chk.json()["duplicate"]["reason"] == "same_reference_url"

    # 3. Re-rendering same reference URL is blocked with 409 unless allow_duplicate=true
    r_ren_dup = client.post(
        "/api/director/render",
        json={
            "title": "Dark Mindset Short #Shorts",
            "replica_url": "https://youtu.be/refLinkOne",
            "language": "en",
            "video_format": "short",
        },
    )
    assert r_ren_dup.status_code == 409

    # 4. Publishing a new filename with the same title or same reference_url is blocked with 409
    with patch("autotube.uploader.youtube_upload.YouTubeUploader.upload_video", return_value="https://youtu.be/shouldNotRun"):
        r2_dup = client.post(
            "/api/director/publish",
            json={
                "filename": "noir_test_2.mp4",
                "title": "Never Explain Your Growth To Fake Friends #Shorts",
                "channel": "english",
            },
        )
        assert r2_dup.status_code == 409

        # Also blocked from Media Gallery publish endpoint (/api/media/publish)
        r_media_dup = client.post(
            "/api/media/publish",
            json={
                "filename": "noir_test_2.mp4",
                "title": "Never Explain Your Growth To Fake Friends #Shorts",
                "channel": "english",
            },
        )
        assert r_media_dup.status_code == 409

        # Explicit override works
        r2_override = client.post(
            "/api/director/publish",
            json={
                "filename": "noir_test_2.mp4",
                "title": "Never Explain Your Growth To Fake Friends #Shorts",
                "channel": "english",
                "allow_duplicate": True,
            },
        )
        assert r2_override.status_code == 200

    # 5. Verify index.html UI uses word-boundary formatter & duplicate pre-check guards
    html = (PROJECT_ROOT / "autotube" / "web" / "templates" / "index.html").read_text(encoding="utf-8")
    assert ".substring(0, 50)" not in html
    assert "formatShortOrLongTitle" in html
    assert "smartClipTitle" in html
    assert "updateTitleCounter" in html
    assert "/api/director/check_duplicate" in html
    assert "director-duplicate-alert" in html
    assert "director-pub-duplicate-alert" in html
    assert "media-duplicate-alert" in html
    assert "director-pub-allow-dup" in html
    assert "publish-allow-dup" in html
