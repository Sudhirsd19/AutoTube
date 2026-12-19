"""Tests verifying blank-frame elimination, YouTube blur-backdrop framing, script-to-visual fidelity, and screenshot audit gates."""

import random
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image, ImageDraw

from autotube.media.hindi_visual_extractor import extract_english_visual_queries
from autotube.media.multi_stock_aggregator import MultiStockAggregator
from autotube.media.visual_quality_gate import VisualQualityGate
from autotube.media.youtube_harvester import YouTubeHarvester
from autotube.utils.ffmpeg_helper import get_ffmpeg_path, get_media_dimensions, get_media_duration
from autotube.video.remotion_bridge import REMOTION_PUBLIC_DIR, RemotionBridge
from autotube.video.video_verifier import inspect_screenshot_pixels, verify_rendered_video_screenshots


def _make_textured_mp4(path: Path, dur: float = 2.0, width: int = 1280, height: int = 720, edge_markers: bool = False) -> None:
    """Create a real playable textured MP4 (with optional left-red / right-blue edge bars to detect horizontal slicing)."""
    img_path = path.with_suffix(".png")
    img = Image.new("RGB", (width, height), (35, 65, 95))
    draw = ImageDraw.Draw(img)
    # Textured checker / diagonal grid across center so it's clearly non-blank
    for x in range(0, width, 80):
        draw.line([(x, 0), (width - x, height)], fill=(210, 180, 90), width=4)
    draw.ellipse((width // 2 - 120, height // 2 - 120, width // 2 + 120, height // 2 + 120), fill=(220, 220, 230))
    if edge_markers:
        # Place bright markers near far-left and far-right edges that naive center-crop (1080x1920) deletes!
        draw.rectangle((10, height // 2 - 100, 110, height // 2 + 100), fill=(255, 20, 20))
        draw.rectangle((width - 110, height // 2 - 100, width - 10, height // 2 + 100), fill=(20, 235, 255))
    img.save(img_path)

    ffmpeg = get_ffmpeg_path()
    subprocess.run(
        [
            ffmpeg, "-y", "-loop", "1", "-i", str(img_path), "-t", f"{dur:.2f}",
            "-r", "30", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(path),
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    img_path.unlink(missing_ok=True)


def _make_blank_navy_mp4(path: Path, dur: float = 2.5, width: int = 1080, height: int = 1920) -> None:
    ffmpeg = get_ffmpeg_path()
    subprocess.run(
        [
            ffmpeg, "-y", "-f", "lavfi", "-i", f"color=c=0x172554:s={width}x{height}:d={dur:.2f}:r=30",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(path),
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def test_pixel_blank_detector_catches_navy_blank_even_with_subtitles(tmp_path):
    """Blank dark-navy center canvas must be caught even when top banner & bottom caption box exist."""
    blank_img = tmp_path / "blank_with_ui.jpg"
    img = Image.new("RGB", (540, 960), (23, 37, 84))  # #172554 navy blank
    draw = ImageDraw.Draw(img)
    # Simulated top yellow banner + bottom caption box
    draw.rectangle((140, 40, 400, 100), fill=(250, 204, 21))
    draw.rectangle((140, 740, 400, 790), fill=(15, 23, 42))
    draw.text((160, 755), "Sample Caption Text", fill=(255, 255, 255))
    img.save(blank_img)

    res_blank = inspect_screenshot_pixels(blank_img)
    assert res_blank["is_blank"] is True
    assert res_blank["ok"] is False

    real_img = tmp_path / "real_scene.jpg"
    r_img = Image.new("RGB", (540, 960), (30, 40, 60))
    r_draw = ImageDraw.Draw(r_img)
    for y in range(180, 700, 35):
        r_draw.line([(40, y), (500, y + 20)], fill=(200, 160, 110), width=5)
    r_img.save(real_img)

    res_real = inspect_screenshot_pixels(real_img)
    assert res_real["is_blank"] is False
    assert res_real["ok"] is True


def test_verify_rendered_video_screenshots_catches_mid_and_end_eof_blank(tmp_path):
    """Multi-point screenshot audit catches scenes that start valid then go blank before scene end."""
    part1 = tmp_path / "good_2s.mp4"
    part2 = tmp_path / "blank_3s.mp4"
    joined = tmp_path / "half_blank.mp4"
    concat_list = tmp_path / "concat.txt"

    _make_textured_mp4(part1, dur=2.0, width=540, height=960)
    _make_blank_navy_mp4(part2, dur=3.0, width=540, height=960)
    concat_list.write_text(
        f"file '{part1.as_posix()}'\nfile '{part2.as_posix()}'\n",
        encoding="utf-8",
    )
    ffmpeg = get_ffmpeg_path()
    subprocess.run(
        [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list), "-c", "copy", str(joined)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    mock_gate = MagicMock()
    mock_gate.verify.return_value = {"accepted": True, "confidence": 95, "coverage": 95, "reason": "ok", "mode": "frame_qa"}

    audit = verify_rendered_video_screenshots(
        video_path=joined,
        scenes=[{"narration": "Test scene narration", "visual_subject": "test"}],
        audit_dir=tmp_path / "audit_out",
        cuts=[{"in_seconds": 0.0, "out_seconds": 5.0}],
        gate=mock_gate,
    )
    assert audit["passed"] is False
    assert 1 in audit["blank_scenes"]


def test_youtube_harvester_frames_landscape_without_chopping_edges(tmp_path):
    """Horizontal 16:9 YouTube clips in 9:16 Reels must show full width via blur-backdrop and preserve full duration."""
    src_16x9 = tmp_path / "yt_wide.mp4"
    out_9x16 = tmp_path / "yt_transformed.mp4"
    _make_textured_mp4(src_16x9, dur=3.0, width=1280, height=720, edge_markers=True)

    harvester = YouTubeHarvester()
    res = harvester.transform_clip_anti_copyright(
        input_path=src_16x9,
        output_path=out_9x16,
        duration=4.5,
        orientation="portrait",
    )
    assert res is not None and res.exists()
    w, h = get_media_dimensions(res)
    dur = get_media_duration(res)
    assert (w, h) == (1080, 1920)
    assert dur >= 4.2, f"Clip was shortened below requested duration: {dur}"

    # Extract midpoint frame and confirm left red & right cyan edge markers stayed inside the 1080px width!
    snap = tmp_path / "yt_mid.png"
    ffmpeg = get_ffmpeg_path()
    subprocess.run(
        [ffmpeg, "-y", "-ss", "2.0", "-i", str(res), "-frames:v", "1", str(snap)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    with Image.open(snap) as im:
        rgb = im.convert("RGB")
        # In 1080x608 centered vertically inside 1080x1920 -> center y = 960, x=45 near left edge, x=1035 near right edge
        left_px = rgb.getpixel((45, 960))
        right_px = rgb.getpixel((1035, 960))
        assert left_px[0] > 180 and left_px[1] < 90, f"Left edge of YT clip was cropped off! got {left_px}"
        assert right_px[2] > 180 and right_px[0] < 90, f"Right edge of YT clip was cropped off! got {right_px}"


def test_prepare_staged_clip_loops_short_clip_and_keeps_landscape_visible(tmp_path):
    """_prepare_staged_clip extends short landscape clips via loop + blur backdrop so Remotion never hits EOF blank."""
    bridge = RemotionBridge()
    short_wide = tmp_path / "short_2s.mp4"
    staged = tmp_path / "staged.mp4"
    _make_textured_mp4(short_wide, dur=2.0, width=1280, height=720, edge_markers=True)

    out = bridge._prepare_staged_clip(
        src_path=short_wide,
        dst_path=staged,
        min_duration=5.5,
        is_vertical=True,
        scene_idx=0,
    )
    assert out.exists()
    assert get_media_dimensions(out) == (1080, 1920)
    assert get_media_duration(out) >= 5.7


def test_script_visual_matching_for_sleep_and_blinking_not_hijacked(monkeypatch, tmp_path):
    """Topic word 'दिमाग/brain' must not override scenes literally depicting sleeping in bed or eye blinking."""
    # Force deterministic dictionary extraction (offline)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("autotube.media.hindi_visual_extractor.get_config", lambda: SimpleNamespace(gemini_api_key=""))
    res_sleep = extract_english_visual_queries(
        "गहरी नींद में सोते समय इंसान का शरीर शांत हो जाता है।",
        topic="नींद और दिमाग के अनोखे रहस्य",
        scene_idx=0,
    )
    assert "sleep" in res_sleep["subject"].lower()
    assert not any("neural" in q.lower() for q in res_sleep["search_queries"])

    res_blink = extract_english_visual_queries(
        "बातचीत करते समय सामने वाले की पलकें अचानक तेज़ झपकती हैं।",
        topic="बॉडी लैंग्वेज और माइंड कंट्रोल के राज़",
        scene_idx=1,
    )
    assert any(w in res_blink["subject"].lower() for w in ("blink", "eye"))

    ms = MultiStockAggregator()
    monkeypatch.setattr(ms, "_get_gemini_client", lambda: None)
    plan = ms.plan_visual_scene(
        scene_text="When a person is sleeping deeply in bed at night",
        title="Secrets of Psychology and the Human Brain",
        idx=0,
    )
    assert "sleep" in plan["subject"].lower()
    assert "glowing neural network" not in [m.lower() for m in plan["must_show"]]

    # Verify VisualQualityGate prompt accepts human sleeping scene & tolerates rendered composite UI overlays
    gate = VisualQualityGate()
    captured_prompts = []
    mock_client = MagicMock()

    def capture_gen(model, contents, config):
        captured_prompts.append(contents[-1])
        return MagicMock(text='{"confidence": 92, "coverage": 90, "accepted": true, "reason": "ok", "violations": []}')

    mock_client.models.generate_content.side_effect = capture_gen
    gate._client = mock_client
    tp = tmp_path / "f.png"
    im = Image.new("RGB", (640, 640), (80, 90, 100))
    d = ImageDraw.Draw(im)
    for k in range(0, 640, 20):
        d.line([(k, 0), (640 - k, 640)], fill=(200, 180, 140), width=3)
    im.save(tp)
    res = gate.verify(
        tp,
        narration="Person sleeping in a bedroom",
        scene_plan={"subject": "person sleeping in bed", "is_rendered_composite": True},
    )
    assert res["accepted"] is True
    assert "VALID HUMAN SCENE RULE" in captured_prompts[0]
    assert "FINAL RENDERED COMPOSITE SCREENSHOT" in captured_prompts[0]


def test_render_reel_fails_closed_when_blank_frames_persist(tmp_path):
    """RemotionBridge.render_reel must fail closed instead of returning/uploading a video with blank frames."""
    bridge = RemotionBridge()
    title = f"Blank Gate Verification Test {random.randint(1000, 9999)}"
    good_clip = tmp_path / "good.mp4"
    _make_textured_mp4(good_clip, dur=5.0, width=1080, height=1920)

    def fake_synth(text, output_audio_path, voice, scenes):
        Path(output_audio_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_audio_path).write_bytes(b"RIFF" + b"\x00" * 1024)
        return SimpleNamespace(duration_seconds=3.0, scene_durations=[3.0], words=[])

    def fake_render_blank(composition_id, props_path, output_path, progress_callback=None, is_vertical=True, **kwargs):
        output_path.parent.mkdir(parents=True, exist_ok=True)
        _make_blank_navy_mp4(output_path, dur=3.0, width=540, height=960)
        return output_path

    scenes = [{"scene_number": 1, "narration": "Test scene narration.", "visual_subject": "ocean wave", "search_keywords": ["ocean wave"]}]
    try:
        with patch.object(bridge.tts, "synthesize", side_effect=fake_synth), \
             patch.object(bridge.multi_stock, "get_best_scene_asset", return_value=good_clip), \
             patch.object(bridge, "_acquire_recovery_visual_clip", return_value=None), \
             patch("autotube.media.youtube_harvester.YouTubeHarvester.acquire_clip_for_scene", return_value=None), \
             patch("autotube.media.visual_quality_gate.VisualQualityGate.verify", return_value={"accepted": True, "confidence": 95, "coverage": 95, "reason": "ok", "mode": "frame_qa"}), \
             patch.object(bridge, "_render_remotion_cli", side_effect=fake_render_blank):
            with pytest.raises(RuntimeError, match="Fail-Closed Render Verification Gate"):
                bridge.render_reel(
                    title=title,
                    script_text="Test scene narration.",
                    scenes=scenes,
                    output_dir=tmp_path,
                    visual_mode="multi_cinematic",
                )
    finally:
        from autotube.utils.file_utils import sanitize_filename
        (REMOTION_PUBLIC_DIR / "demo-props" / f"{sanitize_filename(title)}.json").unlink(missing_ok=True)


def test_visual_quality_gate_word_boundary_no_substring_hijack(tmp_path):
    """Substrings like 'sea' in 'research' or 'star' in 'started' or 'joke' in 'joker' must NOT hijack domain rules."""
    gate = VisualQualityGate()
    captured_prompts = []
    mock_client = MagicMock()

    def capture_gen(model, contents, config):
        captured_prompts.append(contents[-1])
        return MagicMock(text='{"confidence": 90, "coverage": 90, "accepted": true, "reason": "ok", "violations": []}')

    mock_client.models.generate_content.side_effect = capture_gen
    gate._client = mock_client

    tp = tmp_path / "f2.png"
    im = Image.new("RGB", (640, 640), (70, 80, 90))
    d = ImageDraw.Draw(im)
    for k in range(0, 640, 20):
        d.line([(k, 0), (640 - k, 640)], fill=(190, 170, 120), width=3)
    im.save(tp)

    res = gate.verify(
        tp,
        narration="The joker started quiet psychology research inside a dim corridor.",
        scene_plan={"subject": "joker corridor psychology"},
    )
    assert res["accepted"] is True
    prompt = captured_prompts[0]
    assert "stand-up comedy stage" not in prompt
    assert "dark cosmic deep space" not in prompt
    assert "underwater deep ocean floor" not in prompt


def test_youtube_harvester_strips_letterbox_black_bars(tmp_path):
    """Baked-in black letterbox bars inside landscape YouTube footage must be cropped off before blur-backdrop framing."""
    src_lb = tmp_path / "yt_letterboxed.mp4"
    out_9x16 = tmp_path / "yt_clean_9x16.mp4"

    # Build 1280x720 video with thick pure-black top/bottom letterbox bars (y<180, y>540) around 1280x360 textured scene
    img_path = tmp_path / "lb.png"
    img = Image.new("RGB", (1280, 720), (0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 180, 1280, 540), fill=(55, 90, 130))  # bright textured inner 16:9 frame
    for x in range(0, 1280, 60):
        draw.line([(x, 185), (1280 - x, 535)], fill=(210, 180, 90), width=6)
    draw.rectangle((10, 280, 100, 440), fill=(255, 20, 20))     # far-left red bar
    draw.rectangle((1180, 280, 1270, 440), fill=(20, 235, 255)) # far-right cyan bar
    img.save(img_path)

    ffmpeg = get_ffmpeg_path()
    subprocess.run(
        [ffmpeg, "-y", "-loop", "1", "-i", str(img_path), "-t", "2.5", "-r", "30", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(src_lb)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    harvester = YouTubeHarvester()
    res = harvester.transform_clip_anti_copyright(input_path=src_lb, output_path=out_9x16, duration=3.0, orientation="portrait")
    assert res is not None and res.exists()
    assert get_media_dimensions(res) == (1080, 1920)

    snap = tmp_path / "lb_mid.png"
    subprocess.run([ffmpeg, "-y", "-ss", "1.2", "-i", str(res), "-frames:v", "1", str(snap)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with Image.open(snap) as im:
        rgb = im.convert("RGB")
        # Both far-left red and far-right cyan markers must stay inside 1080px width
        left_px = rgb.getpixel((45, 960))
        right_px = rgb.getpixel((1035, 960))
        assert left_px[0] > 180 and left_px[1] < 90, f"Left marker cropped! {left_px}"
        assert right_px[2] > 180 and right_px[0] < 90, f"Right marker cropped! {right_px}"
        # Blur-backdrop top region should contain warm textured color (>15 luminance) rather than pure black bars
        top_px = rgb.getpixel((540, 120))
        assert sum(top_px) > 35, f"Black letterbox leaked into blur backdrop! {top_px}"


def test_shorts_builder_case2_frames_landscape_and_fails_closed_on_mismatch(tmp_path):
    """ShortsBuilder Case 2 preserves horizontal width over blur-backdrop and fails closed if fail_on_mismatch=True."""
    from autotube.video.shorts_builder import ShortsBuilder

    builder = ShortsBuilder()
    wide_bg = tmp_path / "bg_16x9.mp4"
    _make_textured_mp4(wide_bg, dur=3.0, width=1280, height=720, edge_markers=True)

    audio_wav = tmp_path / "voice.wav"
    ffmpeg = get_ffmpeg_path()
    subprocess.run(
        [ffmpeg, "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "2.5", str(audio_wav)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    out_ok = tmp_path / "case2_ok.mp4"
    mock_gate_ok = MagicMock()
    mock_gate_ok.verify.return_value = {"accepted": True, "confidence": 95, "coverage": 95, "reason": "ok", "mode": "frame_qa"}

    with patch("autotube.media.visual_quality_gate.VisualQualityGate", return_value=mock_gate_ok):
        res_ok = builder.build_short(
            audio_path=audio_wav,
            output_path=out_ok,
            background_video=wide_bg,
            scenes=[{"narration": "Test narration", "visual_subject": "person"}],
            fail_on_mismatch=True,
        )
    assert res_ok is not None and res_ok.exists()
    snap = tmp_path / "case2_mid.png"
    subprocess.run([ffmpeg, "-y", "-ss", "1.2", "-i", str(res_ok), "-frames:v", "1", str(snap)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with Image.open(snap) as im:
        rgb = im.convert("RGB")
        assert rgb.getpixel((45, 960))[0] > 170
        assert rgb.getpixel((1035, 960))[2] > 170

    # Fail-closed when Vision audit rejects off-script scene
    out_bad = tmp_path / "case2_bad.mp4"
    mock_gate_bad = MagicMock()
    mock_gate_bad.verify.return_value = {"accepted": False, "confidence": 35, "coverage": 30, "reason": "Off-script ruin", "mode": "frame_qa"}
    with patch("autotube.media.visual_quality_gate.VisualQualityGate", return_value=mock_gate_bad):
        with pytest.raises(RuntimeError, match="Off-script/mismatched scenes"):
            builder.build_short(
                audio_path=audio_wav,
                output_path=out_bad,
                background_video=wide_bg,
                scenes=[{"narration": "Lie detection micro expression", "visual_subject": "human face"}],
                fail_on_mismatch=True,
            )


def test_remotion_bridge_fails_closed_on_unresolved_mismatched_scenes(tmp_path):
    """RemotionBridge.render_reel refuses to return/publish when mismatched_scenes remain after audit."""
    bridge = RemotionBridge()
    title = f"Mismatch Gate Test {random.randint(1000, 9999)}"
    good_clip = tmp_path / "good_m.mp4"
    _make_textured_mp4(good_clip, dur=5.0, width=1080, height=1920)

    def fake_synth(text, output_audio_path, voice, scenes):
        Path(output_audio_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_audio_path).write_bytes(b"RIFF" + b"\x00" * 1024)
        return SimpleNamespace(duration_seconds=3.0, scene_durations=[3.0], words=[])

    def fake_render_textured(composition_id, props_path, output_path, progress_callback=None, is_vertical=True, **kwargs):
        output_path.parent.mkdir(parents=True, exist_ok=True)
        _make_textured_mp4(output_path, dur=3.0, width=540, height=960)
        return output_path

    scenes = [{"scene_number": 1, "narration": "Person talking about deception.", "visual_subject": "person talking", "search_keywords": ["person talking"]}]
    try:
        with patch.object(bridge.tts, "synthesize", side_effect=fake_synth), \
             patch.object(bridge.multi_stock, "get_best_scene_asset", return_value=good_clip), \
             patch.object(bridge, "_acquire_recovery_visual_clip", return_value=None), \
             patch("autotube.media.youtube_harvester.YouTubeHarvester.acquire_clip_for_scene", return_value=None), \
             patch("autotube.media.visual_quality_gate.VisualQualityGate.verify", return_value={"accepted": True, "confidence": 92, "coverage": 90, "reason": "ok", "mode": "frame_qa"}), \
             patch("autotube.video.video_verifier.verify_rendered_video_screenshots", return_value={"passed": False, "blank_scenes": [], "mismatched_scenes": [1], "scenes": [{"scene": 1, "passed": False, "reason": "Wrong stone temple"}]}), \
             patch.object(bridge, "_render_remotion_cli", side_effect=fake_render_textured):
            with pytest.raises(RuntimeError, match="Off-script/mismatched frames"):
                bridge.render_reel(
                    title=title,
                    script_text="Person talking about deception.",
                    scenes=scenes,
                    output_dir=tmp_path,
                    visual_mode="multi_cinematic",
                )
    finally:
        from autotube.utils.file_utils import sanitize_filename
        (REMOTION_PUBLIC_DIR / "demo-props" / f"{sanitize_filename(title)}.json").unlink(missing_ok=True)
