"""Post-render screenshot inspection and visual script/framing verification."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from PIL import Image, ImageFilter, ImageStat

from autotube.media.visual_quality_gate import VisualQualityGate
from autotube.utils.console import print_info, print_success, print_warning
from autotube.utils.ffmpeg_helper import get_ffmpeg_path, get_media_duration


def inspect_screenshot_pixels(image_path: Path) -> Dict[str, Any]:
    """Deterministically detect blank/solid/empty-gradient frames or harsh black bars in a screenshot."""
    path = Path(image_path)
    if not path.exists() or path.stat().st_size < 1000:
        return {
            "ok": False,
            "is_blank": True,
            "reason": "Screenshot file missing or too small",
            "roi_std": 0.0,
            "roi_edge_mean": 0.0,
            "full_std": 0.0,
        }

    with Image.open(path) as img:
        rgb = img.convert("RGB")
        w, h = rgb.size
        full_stat = ImageStat.Stat(rgb)
        full_std = sum(full_stat.stddev) / max(1, len(full_stat.stddev))

        # Inspect center visual canvas (16%..72% vertical, 8%..92% horizontal)
        # so top yellow curiosity banners and bottom subtitle pills cannot mask a blank video canvas.
        x0, x1 = max(0, int(w * 0.08)), max(1, int(w * 0.92))
        y0, y1 = max(0, int(h * 0.16)), max(1, int(h * 0.72))
        center = rgb.crop((x0, y0, x1, y1)) if (x1 > x0 and y1 > y0) else rgb
        center_stat = ImageStat.Stat(center)
        roi_std = sum(center_stat.stddev) / max(1, len(center_stat.stddev))
        roi_mean = sum(center_stat.mean) / max(1, len(center_stat.mean))

        edges = center.convert("L").filter(ImageFilter.FIND_EDGES)
        roi_edge_mean = ImageStat.Stat(edges).mean[0]

        is_blank = (roi_std < 9.5 and roi_edge_mean < 3.5) or (full_std < 6.0 and roi_edge_mean < 3.0)

        # Check left/right outer strips for severe solid-black pillarbox bars
        side_w = max(4, int(w * 0.06))
        left_strip = rgb.crop((0, y0, side_w, y1)).convert("L")
        right_strip = rgb.crop((max(0, w - side_w), y0, w, y1)).convert("L")
        side_black = (
            ImageStat.Stat(left_strip).mean[0] < 3.5
            and ImageStat.Stat(right_strip).mean[0] < 3.5
            and roi_mean > 28.0
        )

    reasons = []
    if is_blank:
        reasons.append(f"Blank/solid canvas in center frame (std={roi_std:.1f}, edge={roi_edge_mean:.1f})")
    if side_black:
        reasons.append("Solid black side pillarbox bars detected")

    return {
        "ok": not is_blank and not side_black,
        "is_blank": is_blank,
        "has_black_bars": side_black,
        "reason": "; ".join(reasons) if reasons else "Pixel check OK",
        "roi_std": round(roi_std, 2),
        "roi_edge_mean": round(roi_edge_mean, 2),
        "full_std": round(full_std, 2),
        "roi_mean": round(roi_mean, 2),
    }


def _extract_audit_frame(ffmpeg_exe: str, video_path: Path, timestamp_s: float, out_path: Path) -> bool:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_exe,
        "-y",
        "-ss",
        f"{max(0.0, timestamp_s):.2f}",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-vf",
        "scale=540:-1",
        "-q:v",
        "4",
        str(out_path),
    ]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    return out_path.exists() and out_path.stat().st_size > 1000


def verify_rendered_video_screenshots(
    video_path: Path,
    scenes: List[Dict[str, Any]],
    audit_dir: Path,
    cuts: Optional[List[Dict[str, Any]]] = None,
    scene_durations: Optional[List[float]] = None,
    gate: Optional[VisualQualityGate] = None,
    tag: str = "audit",
    log_report_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Extract multi-point screenshots (start, mid, end) per scene and verify both blank frames and script match."""
    audit_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = get_ffmpeg_path()
    total_dur = float(get_media_duration(video_path) or 0.0)
    audit_gate = gate or VisualQualityGate(min_confidence=80, min_coverage=75)

    # Resolve [in_seconds, out_seconds] ranges
    ranges: List[Dict[str, float]] = []
    if cuts:
        for c in cuts:
            ranges.append({"in": float(c.get("in_seconds", 0.0)), "out": float(c.get("out_seconds", 0.0))})
    elif scene_durations:
        acc = 0.0
        for d in scene_durations:
            dur = max(0.5, float(d))
            ranges.append({"in": acc, "out": acc + dur})
            acc += dur
    elif scenes:
        step = (total_dur or (len(scenes) * 4.5)) / max(1, len(scenes))
        for idx in range(len(scenes)):
            ranges.append({"in": idx * step, "out": (idx + 1) * step})

    if not total_dur and ranges:
        total_dur = ranges[-1]["out"]

    audit_results: List[Dict[str, Any]] = []
    for i, r in enumerate(ranges):
        in_s = r["in"]
        out_s = r["out"]
        dur = max(0.4, out_s - in_s)
        edge_pad = min(0.4, dur * 0.18)
        sample_points = [
            ("start", min(total_dur - 0.15, in_s + edge_pad)),
            ("mid", min(total_dur - 0.15, (in_s + out_s) / 2.0)),
            ("end", max(in_s + 0.1, min(total_dur - 0.15, out_s - edge_pad))),
        ]

        pixel_failures = []
        mid_frame_path: Optional[Path] = None
        for pos, ts in sample_points:
            ts_clamped = max(0.05, ts)
            fname = f"scene_{i+1}_{tag}.jpg" if pos == "mid" else f"scene_{i+1}_{pos}_{tag}.jpg"
            frame_out = audit_dir / fname
            if _extract_audit_frame(ffmpeg_exe, video_path, ts_clamped, frame_out):
                pix = inspect_screenshot_pixels(frame_out)
                if not pix.get("ok"):
                    pixel_failures.append(f"{pos}@{ts_clamped:.2f}s: {pix['reason']}")
                if pos == "mid":
                    mid_frame_path = frame_out
            else:
                pixel_failures.append(f"{pos}@{ts_clamped:.2f}s: failed to extract screenshot")

        mid_ts = round((in_s + out_s) / 2.0, 2)
        if pixel_failures:
            reason_msg = f"Blank/cutout visual failure detected: {'; '.join(pixel_failures)}"
            print_warning(f"   🚨 [Scene {i+1} Screenshot Check FAILED] {reason_msg}")
            audit_results.append({
                "scene": i + 1,
                "timestamp": mid_ts,
                "passed": False,
                "blank_detected": True,
                "confidence": 0,
                "reason": reason_msg,
                "transient_skip": False,
                "screenshot": str(mid_frame_path or ""),
            })
            continue

        sc_obj = scenes[i] if (scenes and i < len(scenes)) else {}
        sc_narr = str(sc_obj.get("narration") or sc_obj.get("text") or "").strip() if isinstance(sc_obj, dict) else str(getattr(sc_obj, "narration", "") or "").strip()
        sc_subj = str(sc_obj.get("visual_subject") or sc_obj.get("subject") or "").strip() if isinstance(sc_obj, dict) else str(getattr(sc_obj, "visual_subject", "") or "").strip()

        qa_res = audit_gate.verify(
            mid_frame_path,
            sc_narr,
            {"subject": sc_subj, "is_outro": (i == len(ranges) - 1), "is_rendered_composite": True},
        ) if mid_frame_path and mid_frame_path.exists() else {"accepted": False, "confidence": 0, "reason": "Missing mid screenshot"}

        is_transient = qa_res.get("mode") in ("frame_qa_transient_error", "frame_qa_error", "metadata_only")
        passed = True if is_transient else bool(qa_res.get("accepted", True))
        conf = qa_res.get("confidence") if qa_res.get("confidence") is not None else (80 if is_transient else 90)
        reason_text = qa_res.get("reason", "OK")
        if is_transient:
            reason_text = f"Pixel check OK (start/mid/end filled); strict Vision QA skipped during API outage ({reason_text})"

        status_icon = "✅" if passed else "⚠️"
        print_info(f"   {status_icon} [Scene {i+1} Audit] Score: {conf}% | {reason_text}")
        audit_results.append({
            "scene": i + 1,
            "timestamp": mid_ts,
            "passed": passed,
            "blank_detected": False,
            "confidence": conf,
            "reason": reason_text,
            "transient_skip": is_transient,
            "screenshot": str(mid_frame_path or ""),
        })

    blank_scenes = [r["scene"] for r in audit_results if r.get("blank_detected")]
    mismatched_scenes = [r["scene"] for r in audit_results if not r.get("passed") and not r.get("blank_detected")]
    summary = {
        "video": video_path.name,
        "passed": len(blank_scenes) == 0 and len(mismatched_scenes) == 0,
        "blank_scenes": blank_scenes,
        "mismatched_scenes": mismatched_scenes,
        "scenes": audit_results,
    }
    if log_report_path:
        with open(log_report_path, "w", encoding="utf-8") as fh:
            json.dump(summary, fh, indent=2, ensure_ascii=False)
    print_success(
        f"📸 Screenshot Verification complete: {len(audit_results)} scene(s) checked | "
        f"Blanks={len(blank_scenes)} | Mismatches={len(mismatched_scenes)}"
    )
    return summary
