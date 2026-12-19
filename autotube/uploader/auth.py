"""YouTube OAuth2 Authentication Manager with robust Windows browser launching."""

import socket
import os
import sys

# Force IPv4 resolution on Windows to prevent WinError 10060 hangs on unrouted IPv6 networks
_orig_getaddrinfo = socket.getaddrinfo
def _ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    if family == 0 or family == socket.AF_UNSPEC:
        family = socket.AF_INET
    return _orig_getaddrinfo(host, port, family, type, proto, flags)
socket.getaddrinfo = _ipv4_getaddrinfo
import webbrowser
import wsgiref.simple_server
import json
from pathlib import Path
from typing import Optional, Dict, Any
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import (
    InstalledAppFlow,
    _ExclusiveWSGIServer,
    _RedirectWSGIApp,
    _WSGIRequestHandler,
)
from autotube.config import PROJECT_ROOT, get_config
from autotube.utils.console import (
    console,
    print_error,
    print_info,
    print_panel,
    print_success,
    print_warning,
)

YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]


_WARNED_MISSING_SCOPES_PATHS: set[str] = set()


class YouTubeAuth:
    """Manages YouTube OAuth 2.0 Credentials with multi-channel support."""

    def __init__(
        self,
        channel: str = "english",
        client_secrets_file: Optional[Path] = None,
        token_file: Optional[Path] = None,
    ):
        cfg = get_config()
        self.channel = (channel or "english").lower().strip()
        self.client_secrets_file = (
            client_secrets_file or cfg.youtube.client_secrets_file
        )
        self.token_file = token_file or self.resolve_token_file(self.channel)

    @classmethod
    def resolve_token_file(cls, channel: str) -> Path:
        """Resolve the appropriate token file for a channel with legacy fallback."""
        ch = (channel or "english").lower().strip()
        ch_token = PROJECT_ROOT / "config" / f"token_{ch}.json"
        if ch_token.exists() and ch_token.stat().st_size > 0:
            return ch_token
        legacy_token = PROJECT_ROOT / "config" / "token.json"
        if ch == "english" and not ch_token.exists() and legacy_token.exists() and legacy_token.stat().st_size > 0:
            return legacy_token
        return ch_token

    def is_authenticated(self) -> bool:
        """Check whether valid credentials exist or can be refreshed without interactive prompt."""
        try:
            creds = self.get_credentials(interactive=False)
            return bool(creds and creds.valid)
        except Exception:
            return False

    def _load_credentials_from_file(self, token_path: Path) -> Optional[Credentials]:
        """Load credentials using the token's granted scopes so old tokens still refresh cleanly."""
        if not token_path.exists() or token_path.stat().st_size == 0:
            return None
        load_scopes = YOUTUBE_SCOPES
        try:
            tok_data = json.loads(token_path.read_text(encoding="utf-8"))
            granted = tok_data.get("scopes")
            if isinstance(granted, list) and granted:
                load_scopes = [str(s) for s in granted if s]
                missing = [s for s in YOUTUBE_SCOPES if s not in load_scopes]
                path_key = str(token_path.resolve())
                if missing and path_key not in _WARNED_MISSING_SCOPES_PATHS:
                    _WARNED_MISSING_SCOPES_PATHS.add(path_key)
                    print_warning(
                        f"Token for '{self.channel}' lacks optional scopes {missing}; "
                        "re-authenticate once in Settings/OAuth to enable pinned comments and Analytics API."
                    )
        except Exception:
            load_scopes = YOUTUBE_SCOPES
        return Credentials.from_authorized_user_file(str(token_path), load_scopes)

    def get_credentials(self, interactive: bool = True) -> Optional[Credentials]:
        """Obtain valid user credentials from storage or run OAuth flow."""
        creds = None
        if self.token_file.exists() and self.token_file.stat().st_size > 0:
            try:
                creds = self._load_credentials_from_file(self.token_file)
            except Exception as e:
                print_warning(f"Existing token for '{self.channel}' could not be loaded: {e}")

        # English legacy fallback ONLY if token_english.json does not exist
        if (not creds or not creds.valid) and self.channel == "english" and not self.token_file.exists():
            legacy = PROJECT_ROOT / "config" / "token.json"
            if legacy.exists() and legacy != self.token_file and legacy.stat().st_size > 0:
                try:
                    creds = self._load_credentials_from_file(legacy)
                except Exception:
                    pass

        # If credentials exist and are valid, return them immediately
        if creds and creds.valid:
            return creds

        # If expired, attempt refresh using refresh_token
        if creds and creds.expired and creds.refresh_token:
            try:
                print_info(f"Refreshing expired YouTube OAuth token for '{self.channel}' channel...")
                creds.refresh(Request())
                self.token_file.parent.mkdir(parents=True, exist_ok=True)
                with open(self.token_file, "w", encoding="utf-8") as token:
                    token.write(creds.to_json())
                if self.channel == "english":
                    try:
                        with open(PROJECT_ROOT / "config" / "token.json", "w", encoding="utf-8") as token:
                            token.write(creds.to_json())
                    except Exception:
                        pass
                print_success(f"YouTube credentials refreshed and saved to {self.token_file}")
                return creds
            except Exception as e:
                print_warning(f"Token refresh for '{self.channel}' failed: {e}. Re-authenticating...")
                creds = None

        # If non-interactive mode (e.g. background web request), do NOT block on local server
        if not interactive:
            return None

        if not self.client_secrets_file.exists():
            print_error(
                f"Client secrets file not found at: '{self.client_secrets_file}'\n"
                f"Please place client_secrets.json in config/ directory."
            )
            return None

        print_info("Starting OAuth2 local authentication server...")
        flow = InstalledAppFlow.from_client_secrets_file(
            str(self.client_secrets_file), YOUTUBE_SCOPES
        )

        # Bind local server on available port
        wsgi_app = _RedirectWSGIApp(
            "AutoTube Authentication Successful! You can close this browser tab."
        )
        local_server = wsgiref.simple_server.make_server(
            "localhost",
            0,
            wsgi_app,
            server_class=_ExclusiveWSGIServer,
            handler_class=_WSGIRequestHandler,
        )

        flow.redirect_uri = f"http://localhost:{local_server.server_port}/"
        auth_url, _ = flow.authorization_url(
            prompt="consent", access_type="offline"
        )

        # Save auth URL to file for easy access
        auth_file = PROJECT_ROOT / "config" / "auth_url.txt"
        auth_file.write_text(auth_url, encoding="utf-8")

        print_panel(
            f"[bold yellow]Google Login URL Ready:[/bold yellow]\n\n"
            f"[bold cyan]{auth_url}[/bold cyan]\n\n"
            f"[dim]URL has also been saved to config/auth_url.txt[/dim]",
            title="YouTube Login Authorization",
        )

        # Launch default browser in foreground on Windows
        if sys.platform == "win32":
            try:
                os.startfile(auth_url)
            except Exception:
                webbrowser.open(auth_url)
        else:
            webbrowser.open(auth_url)

        print_info("Waiting for authorization approval in browser...")
        local_server.timeout = 180  # 3 minutes timeout
        local_server.handle_request()

        try:
            if wsgi_app.last_request_uri:
                auth_response = wsgi_app.last_request_uri.replace(
                    "http:", "https:"
                )
                flow.fetch_token(authorization_response=auth_response)
                creds = flow.credentials
            else:
                print_warning("No authorization response received within timeout.")
                return None
        except Exception as fe:
            print_error(f"Failed to fetch token from response: {fe}")
            return None
        finally:
            local_server.server_close()

        # Save token for all future runs
        if creds:
            is_valid, id_msg = self.verify_channel_identity(creds=creds)
            if not is_valid:
                print_error(f"❌ REJECTING TOKEN: {id_msg}")
                return None

            self.token_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.token_file, "w", encoding="utf-8") as token:
                token.write(creds.to_json())
            if self.channel == "english":
                try:
                    with open(PROJECT_ROOT / "config" / "token.json", "w", encoding="utf-8") as token:
                        token.write(creds.to_json())
                except Exception:
                    pass
            print_success(f"YouTube credentials saved to {self.token_file} ({id_msg})")

        return creds

    def verify_channel_identity(self, creds: Optional[Credentials] = None) -> tuple[bool, str]:
        """Verify whether authenticated credentials match the configured channel handle/name."""
        ch_cfg_file = PROJECT_ROOT / "config" / "channels_config.json"
        if not ch_cfg_file.exists():
            return True, "No channels_config.json found to validate against."

        try:
            import json
            cfg_data = json.loads(ch_cfg_file.read_text(encoding="utf-8"))
            channel_meta = cfg_data.get("channels", {}).get(self.channel, {})
            expected_handle = (channel_meta.get("handle") or "").lower().strip()
            expected_name = (channel_meta.get("name") or "").lower().strip()

            other_channels = {}
            for other_k, other_v in cfg_data.get("channels", {}).items():
                if other_k != self.channel:
                    other_channels[other_k] = {
                        "handle": (other_v.get("handle") or "").lower().strip(),
                        "name": (other_v.get("name") or "").lower().strip(),
                    }

            if not creds:
                creds = self.get_credentials(interactive=False)
            if not creds:
                return False, f"Channel '{self.channel}' is not authenticated."

            from googleapiclient.discovery import build
            yt = build("youtube", "v3", credentials=creds)
            resp = yt.channels().list(part="snippet", mine=True).execute()
            items = resp.get("items", [])
            if not items:
                return False, "No YouTube channel associated with this Google Account."

            actual_snippet = items[0].get("snippet", {})
            actual_handle = (actual_snippet.get("customUrl") or "").lower().strip()
            actual_title = (actual_snippet.get("title") or "").lower().strip()

            # Check if actual matches one of the OTHER channels (critical mixup!)
            for other_k, other_meta in other_channels.items():
                other_h = other_meta.get("handle")
                other_n = other_meta.get("name")
                if (other_h and other_h == actual_handle) or (other_n and other_n in actual_title):
                    return False, (
                        f"CRITICAL CHANNEL MISMATCH: Target channel '{self.channel}' expects "
                        f"{expected_handle or expected_name}, but credentials belong to '{other_k}' "
                        f"({actual_snippet.get('title')} / {actual_snippet.get('customUrl')})!"
                    )

            # Check if actual matches expected handle
            if expected_handle and actual_handle and expected_handle != actual_handle:
                return False, (
                    f"Channel handle mismatch: expected '{expected_handle}', "
                    f"got '{actual_snippet.get('customUrl')}'"
                )

            return True, f"Verified as '{actual_snippet.get('title')}' ({actual_snippet.get('customUrl')})"
        except Exception as e:
            print_warning(f"Could not verify channel identity for '{self.channel}': {e}")
            return True, f"Check bypassed due to API error: {e}"

    def get_channel_info(self) -> Optional[Dict[str, Any]]:
        """Fetch title, customUrl, thumbnail, and stats for this channel."""
        creds = self.get_credentials(interactive=False)
        if not creds:
            return None
        try:
            from googleapiclient.discovery import build
            yt = build("youtube", "v3", credentials=creds)
            resp = yt.channels().list(part="snippet,contentDetails,statistics", mine=True).execute()
            items = resp.get("items", [])
            if items:
                item = items[0]
                snippet = item.get("snippet", {})
                stats = item.get("statistics", {})
                return {
                    "channel": self.channel,
                    "channel_id": item.get("id"),
                    "title": snippet.get("title", ""),
                    "custom_url": snippet.get("customUrl", ""),
                    "thumbnail": snippet.get("thumbnails", {}).get("default", {}).get("url", ""),
                    "subscriber_count": stats.get("subscriberCount", "0"),
                    "video_count": stats.get("videoCount", "0"),
                    "view_count": stats.get("viewCount", "0"),
                }
        except Exception as e:
            print_warning(f"Could not fetch channel info for {self.channel}: {e}")
        return None


resolve_token_file = YouTubeAuth.resolve_token_file

