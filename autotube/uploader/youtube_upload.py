"""YouTube video upload manager using YouTube Data API v3."""

import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import List, Optional
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload
from autotube.config import get_config
from autotube.uploader.auth import YouTubeAuth
from autotube.utils.console import print_error, print_info, print_success, print_warning
from autotube.utils.title_utils import format_youtube_title


class YouTubeUploader:
    """Uploads videos and sets thumbnails and metadata on YouTube with multi-channel support."""

    def __init__(self, auth: Optional[YouTubeAuth] = None, channel: str = "english"):
        self.channel = (channel or "english").lower().strip()
        self.auth = auth or YouTubeAuth(channel=self.channel)
        self.cfg = get_config()
        self.last_error: Optional[str] = None

    def upload_video(
        self,
        video_path: Path,
        title: str,
        description: str,
        tags: Optional[List[str]] = None,
        privacy_status: Optional[str] = None,
        category_id: Optional[str] = None,
        publish_at: Optional[str] = None,
        thumbnail_path: Optional[Path] = None,
        pinned_comment: Optional[str] = None,
        chapters: Optional[List[tuple]] = None,
        channel: Optional[str] = None,
        content_type: str = "standard",
        interactive: bool = True,
    ) -> Optional[str]:
        """Upload video file to YouTube with metadata, optional thumbnail and auto engagement comment."""
        if not video_path.exists():
            print_error(f"Video file not found: {video_path}")
            return None

        active_channel = (channel or self.channel or "english").lower().strip()

        # Content-channel safety guard: prevent uploading English video to Hindi channel or vice-versa
        is_devanagari = any("\u0900" <= c <= "\u097f" for c in f"{title} {description or ''}")
        stem_lower = video_path.stem.lower()
        is_stem_hi = stem_lower.endswith("_hi") or "_hindi" in stem_lower
        is_stem_en = stem_lower.endswith("_en") or "_english" in stem_lower

        if active_channel == "hindi":
            words = re.findall(r"[a-zA-Z]+", f"{title} {description or ''}")
            if not is_devanagari and not is_stem_hi and (is_stem_en or len(words) >= 6):
                en_auth = YouTubeAuth(channel="english")
                if en_auth.is_authenticated():
                    print_warning(
                        f"🛡️ SAFETY GUARD: Content is in English. Automatically rerouting upload from 'hindi' "
                        f"to 'english' channel (@cosmochro) to prevent cross-channel upload bug."
                    )
                    active_channel = "english"
                else:
                    print_error(
                        f"🛡️ SAFETY GUARD BLOCKED UPLOAD: Content is in English but target channel is 'hindi' "
                        f"and 'english' channel is not authenticated. Refusing cross-channel upload."
                    )
                    self.last_error = "English content blocked from Hindi channel"
                    return None
        elif active_channel == "english":
            if is_devanagari or is_stem_hi:
                hi_auth = YouTubeAuth(channel="hindi")
                if hi_auth.is_authenticated():
                    print_warning(
                        f"🛡️ SAFETY GUARD: Content is in Hindi/Devanagari. Automatically rerouting upload from 'english' "
                        f"to 'hindi' channel (@bgyanmantra) to prevent cross-channel upload bug."
                    )
                    active_channel = "hindi"
                else:
                    print_error(
                        f"🛡️ SAFETY GUARD BLOCKED UPLOAD: Content is in Hindi but target channel is 'english' "
                        f"and 'hindi' channel is not authenticated. Refusing cross-channel upload."
                    )
                    self.last_error = "Hindi content blocked from English channel"
                    return None

        active_auth = YouTubeAuth(channel=active_channel)
        creds = active_auth.get_credentials(interactive=interactive)
        if not creds:
            print_error(f"Cannot upload: YouTube authentication credentials missing for channel '{active_channel}'.")
            self.last_error = f"Missing credentials for {active_channel}"
            return None

        # Critical channel identity verification: prevent uploading if token belongs to the wrong channel
        auth_check = active_auth.verify_channel_identity(creds=creds)
        if isinstance(auth_check, (tuple, list)) and len(auth_check) >= 2:
            is_verified_channel, identity_msg = auth_check[0], auth_check[1]
        elif isinstance(auth_check, bool):
            is_verified_channel, identity_msg = auth_check, ("Channel verified" if auth_check else "Channel verification failed")
        else:
            is_verified_channel, identity_msg = True, "Verified"
        if not is_verified_channel:
            print_error(f"🛡️ CRITICAL IDENTITY MISMATCH: {identity_msg}")
            self.last_error = f"Identity Mismatch: {identity_msg}"
            return None

        privacy = privacy_status or self.cfg.youtube.default_privacy
        category = category_id or self.cfg.youtube.default_category

        if not category_id:
            try:
                ch_cfg_path = Path("config/channels_config.json")
                if ch_cfg_path.exists():
                    ch_data = json.loads(ch_cfg_path.read_text(encoding="utf-8"))
                    ch_cat = ch_data.get("channels", {}).get(active_channel, {}).get("default_category")
                    if ch_cat:
                        category = str(ch_cat)
            except Exception:
                pass

        is_short = "#Shorts" in title or (tags and "#Shorts" in tags)
        if content_type == "vedic":
            base_viral_tags = [
                "Shorts",
                "YouTube Shorts",
                "Sanatan Dharma",
                "Vedic Wisdom",
                "Spiritual",
                "Hindi Motivation",
                "Bhakti",
                "Viral",
            ]
        elif content_type == "custom_studio":
            base_viral_tags = ["Shorts", "YouTube Shorts"] if is_short else []
        elif is_short:
            if active_channel == "hindi":
                base_viral_tags = [
                    "Shorts",
                    "YouTube Shorts",
                    "Viral",
                    "Trending",
                    "Hindi Facts",
                    "Rahasya",
                    "Bharat",
                    "Itihas",
                    "Vigyan",
                    "Amazing Facts Hindi",
                ]
            else:
                tag_blob = " ".join([title or ""] + list(tags or [])).lower()
                is_dark_mindset = str(category) == "24" or any(
                    kw in tag_blob
                    for kw in (
                        "joker", "mindset", "psychology", "stoic", "sigma",
                        "batman", "dark truth", "philosophy", "motivation", "mental",
                    )
                )
                if is_dark_mindset:
                    base_viral_tags = [
                        "Shorts",
                        "YouTube Shorts",
                        "Dark Psychology",
                        "Mindset",
                        "Motivation",
                    ]
                else:
                    base_viral_tags = [
                        "Shorts",
                        "Space",
                        "Universe",
                        "Cosmology",
                        "Science Facts",
                        "Astronomy",
                        "Quantum Physics",
                    ]
        else:
            base_viral_tags = [
                "Documentary",
                "Full Documentary",
                "Sci-Fi",
                "History",
                "Space Mysteries",
                "Science",
                "Cosmic",
                "Universe",
            ]
        clean_tags = list(dict.fromkeys((tags or []) + base_viral_tags))

        # Automatic Shorts-to-Long Funnel cross-promotion is ONLY enabled if explicitly
        # requested (content_type == "funnel") and a valid documentary is provided.
        # It is NEVER blindly injected into custom studio videos or standard uploads.
        funnel_desc = ""
        funnel_pin = ""
        if content_type == "funnel" and is_short:
            latest_long = None
            latest_long_file = Path("config/latest_longform_video.json")
            if latest_long_file.exists():
                try:
                    latest_long = json.loads(latest_long_file.read_text(encoding="utf-8"))
                except Exception:
                    pass
            if latest_long and latest_long.get("video_url") and latest_long.get("title"):
                l_url = latest_long["video_url"]
                l_title = latest_long["title"]
                funnel_desc = (
                    f"\n🎬 MUST WATCH FULL 16:9 DOCUMENTARY:\n"
                    f"👉 {l_title}\n"
                    f"🔗 {l_url}\n"
                )
                funnel_pin = f"\n\n🎬 Watch Full 16:9 Documentary: {l_url}"

        # Automatic Interactive YouTube Chapters for Long Videos
        chapters_block = ""
        if not is_short and chapters:
            chapter_lines = ["\n📌 CHAPTERS / TIMESTAMPS:"]
            for sec, ch_name in chapters:
                m, s = divmod(int(sec), 60)
                chapter_lines.append(f"{m:02d}:{s:02d} - {ch_name}")
            chapters_block = "\n".join(chapter_lines) + "\n"

        # Detect Hindi/Devanagari content to ensure correct language CTA and channel identity
        is_devanagari = any("\u0900" <= c <= "\u097f" for c in f"{title} {description or ''}")
        is_hindi = active_channel == "hindi" or is_devanagari

        # Resolve channel handle from config or channel identity
        ch_cfg_file = Path("config/channels_config.json")
        channel_handle = "@bgyanmantra" if is_hindi else "@cosmochro"
        if ch_cfg_file.exists():
            try:
                ch_raw = json.loads(ch_cfg_file.read_text(encoding="utf-8"))
                ch_entry = ch_raw.get("channels", {}).get(active_channel, {})
                if ch_entry.get("handle"):
                    channel_handle = ch_entry["handle"]
            except Exception:
                pass

        sub_link = f"https://www.youtube.com/{channel_handle}?sub_confirmation=1"
        dynamic_tags_line = " ".join(t if t.startswith("#") else f"#{t}" for t in clean_tags[:4])
        if not dynamic_tags_line:
            dynamic_tags_line = "#Shorts #Space #Science"

        if content_type == "vedic":
            vedic_tag_line = dynamic_tags_line
            sub_cta_block = (
                "\n\n"
                + chapters_block
                + "🔔 सनातन धर्म, प्राचीन वैदिक ज्ञान, गीता एवं उपनिषदों की अमर शिक्षाओं के लिए सब्सक्राइब करें:\n"
                f"👉 {sub_link}\n\n"
                "💬 इस पावन सीख के बारे में अपनी राय कमेंट में ज़रूर बताएं!\n"
                "⚡ वीडियो को लाइक करें और परिजनों के साथ शेयर करें।\n\n"
                f"{vedic_tag_line}"
            )
            if pinned_comment:
                if "sub_confirmation=1" not in pinned_comment:
                    effective_pinned_comment = f"{pinned_comment.strip()}\n\n👉 {channel_handle} को अभी सब्सक्राइब करें:\n{sub_link}"
                else:
                    effective_pinned_comment = pinned_comment.strip()
            else:
                effective_pinned_comment = (
                    "🚩 सनातन धर्म और प्राचीन शास्त्रों की अमर सीख के लिए सब्सक्राइब करें! 🙏\n"
                    f"👉 {channel_handle}:\n{sub_link}"
                )
        elif is_hindi:
            sub_cta_block = (
                "\n\n"
                + chapters_block
                + funnel_desc
                + "🔔 रोज़ाना रहस्य, विज्ञान और अद्भुत तथ्यों के लिए सब्सक्राइब करें:\n"
                f"👉 {sub_link}\n\n"
                "💬 इस रहस्य के बारे में आपकी क्या राय है? कमेंट में ज़रूर बताएं!\n"
                "⚡ अपने दोस्तों के साथ भी शेयर करें!\n\n"
                f"{dynamic_tags_line}"
            )
            if pinned_comment:
                if "sub_confirmation=1" not in pinned_comment:
                    effective_pinned_comment = f"{pinned_comment.strip()}{funnel_pin}\n\n👉 {channel_handle} को अभी सब्सक्राइब करें:\n{sub_link}"
                else:
                    effective_pinned_comment = f"{pinned_comment.strip()}{funnel_pin}"
            else:
                effective_pinned_comment = (
                    "🔥 आपको क्या लगता है सच क्या है? नीचे कमेंट में बताएं! 👇\n"
                    f"{funnel_pin}\n"
                    f"👉 रोज़ाना रहस्य और अद्भुत तथ्यों के लिए सब्सक्राइब करें {channel_handle}:\n{sub_link}"
                )
        else:
            sub_cta_block = (
                "\n\n"
                + chapters_block
                + funnel_desc
                + "🔔 SUBSCRIBE for Daily Cosmic Mysteries & Mind-Blowing Facts:\n"
                f"👉 {sub_link}\n\n"
                "💬 Which revelation shocked you the most? Drop your comment below!\n"
                "⚡ Share this video with a friend who loves science & mysteries!\n\n"
                f"{dynamic_tags_line}"
            )
            if pinned_comment:
                if "sub_confirmation=1" not in pinned_comment:
                    effective_pinned_comment = f"{pinned_comment.strip()}{funnel_pin}\n\n👉 Subscribe to {channel_handle} for more:\n{sub_link}"
                else:
                    effective_pinned_comment = f"{pinned_comment.strip()}{funnel_pin}"
            else:
                effective_pinned_comment = (
                    "🔥 What do you think is the real truth? Drop your comment below! 👇\n"
                    f"{funnel_pin}\n"
                    f"👉 Subscribe to {channel_handle} for more deep mysteries:\n{sub_link}"
                )

        # Smart description building: NEVER duplicate hashtags or CTA if already present
        clean_desc = (description or "").strip()
        has_sub_link = "sub_confirmation=1" in clean_desc or "youtube.com/@" in clean_desc
        has_cta = "💬" in clean_desc or "⚡" in clean_desc

        if content_type == "custom_studio":
            # For Custom Story Studio, respect user-provided description 100%
            if not has_sub_link:
                sub_msg = (
                    f"\n\n🔔 रोज़ाना अद्भुत तथ्यों और कहानियों के लिए सब्सक्राइब करें:\n👉 {sub_link}"
                    if is_hindi else
                    f"\n\n🔔 Subscribe to {channel_handle} for daily deep stories and mysteries:\n👉 {sub_link}"
                )
                full_description = (clean_desc + sub_msg)[:5000]
            else:
                full_description = clean_desc[:5000]
        elif has_sub_link:
            full_description = clean_desc[:5000]
        elif has_cta:
            # Already has engagement questions and tags from dynamic metadata generator; only add subscribe CTA
            sub_msg = (
                f"\n\n🔔 रोज़ाना रहस्य और अद्भुत ज्ञान के लिए सब्सक्राइब करें:\n👉 {sub_link}"
                if is_hindi else
                f"\n\n🔔 Subscribe to {channel_handle} for more:\n👉 {sub_link}"
            )
            full_description = (clean_desc + sub_msg)[:5000]
        else:
            full_description = (clean_desc + sub_cta_block)[:5000]

        # If scheduling release, privacy status must be 'private'
        if publish_at:
            privacy = "private"

        lang_audio = "hi" if active_channel == "hindi" else "en-US"
        lang_text = "hi" if active_channel == "hindi" else "en"

        safe_title = format_youtube_title(
            title,
            is_short=("#short" in (title or "").lower()),
            max_length=100,
        )

        body = {
            "snippet": {
                "title": safe_title,  # Word-boundary safe YouTube title (max 100 chars)
                "description": full_description,
                "tags": clean_tags[:500],
                "categoryId": str(category),
                "defaultAudioLanguage": lang_audio,
                "defaultLanguage": lang_text,
            },
            "status": {
                "privacyStatus": privacy,
                "selfDeclaredMadeForKids": False,
            },
        }

        if publish_at:
            body["status"]["publishAt"] = publish_at

        try:
            youtube = build("youtube", "v3", credentials=creds)
            print_info(f"Starting upload for '{video_path.name}' ({privacy} mode)...")

            media = MediaFileUpload(
                str(video_path),
                chunksize=1024 * 1024 * 4,  # 4MB chunks
                resumable=True,
            )

            insert_request = youtube.videos().insert(
                part=",".join(body.keys()),
                body=body,
                media_body=media,
            )

            response = None
            retry_count = 0
            while response is None:
                try:
                    status, response = insert_request.next_chunk()
                    if status:
                        percent = int(status.progress() * 100)
                        print_info(f"Upload progress: {percent}%")
                    retry_count = 0
                except (HttpError, OSError, Exception) as chunk_err:
                    retry_count += 1
                    if retry_count > 8:
                        raise chunk_err
                    wait_time = min(2 ** retry_count, 30)
                    print_warning(f"Network glitch during chunk upload ({chunk_err}). Retrying in {wait_time}s (attempt {retry_count}/8)...")
                    time.sleep(wait_time)

            video_id = response.get("id")
            video_url = f"https://youtu.be/{video_id}"
            print_success(f"Video successfully uploaded! URL: {video_url}")

            # Upload custom thumbnail if provided
            if thumbnail_path and thumbnail_path.exists():
                print_info(f"Uploading custom thumbnail: {thumbnail_path.name}...")
                try:
                    thumb_media = MediaFileUpload(str(thumbnail_path))
                    youtube.thumbnails().set(
                        videoId=video_id,
                        media_body=thumb_media,
                    ).execute()
                    print_success("Thumbnail uploaded successfully!")
                except Exception as te:
                    print_warning(f"Could not set custom thumbnail: {te}")

            # Auto-post engagement comment
            if effective_pinned_comment:
                self.post_comment(video_id=video_id, comment_text=effective_pinned_comment, channel=active_channel)

            # Record genuine multi-chapter 16:9 long documentary only when explicitly specified
            if not is_short and chapters and len(chapters) > 1 and content_type == "documentary" and video_id:
                try:
                    latest_long_file = Path("config/latest_longform_video.json")
                    latest_long_file.parent.mkdir(parents=True, exist_ok=True)
                    latest_long_file.write_text(
                        json.dumps(
                            {
                                "video_id": video_id,
                                "video_url": video_url,
                                "title": title,
                                "uploaded_at": datetime.now().isoformat(),
                            },
                            indent=2,
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )
                    print_info(f"Recorded genuine longform documentary: {video_id}")
                except Exception as se:
                    print_warning(f"Could not save longform video info: {se}")

            return video_url

        except HttpError as e:
            err_text = str(e)
            if "uploadLimitExceeded" in err_text:
                self.last_error = "YouTube Daily Upload Limit Exceeded! Your channel reached its daily limit of video uploads (~6-10 per day). YouTube will reset this limit in 24 hours."
            elif "quotaExceeded" in err_text:
                self.last_error = "YouTube API Quota Exceeded for today (10,000 units/day). Limit resets at midnight Pacific Time."
            else:
                self.last_error = f"YouTube API Error: {e}"
            print_error(f"YouTube API HTTP error: {e}")
            return None
        except Exception as e:
            self.last_error = f"Upload failed: {e}"
            print_error(f"Upload failed: {e}")
            return None

    def post_comment(self, video_id: str, comment_text: str, channel: Optional[str] = None) -> bool:
        """Post a top-level creator comment to maximize user engagement and comments signal."""
        target_ch = (channel or self.channel or "english").lower().strip()
        auth_mgr = YouTubeAuth(channel=target_ch) if channel else self.auth
        creds = auth_mgr.get_credentials()
        if not creds:
            return False

        try:
            youtube = build("youtube", "v3", credentials=creds)
            print_info(f"Posting engagement question on video {video_id}...")
            youtube.commentThreads().insert(
                part="snippet",
                body={
                    "snippet": {
                        "videoId": video_id,
                        "topLevelComment": {
                            "snippet": {
                                "textOriginal": comment_text,
                            }
                        },
                    }
                },
            ).execute()
            print_success("Creator engagement comment posted successfully!")
            return True
        except Exception as e:
            print_warning(f"Could not post creator comment: {e}")
            return False
