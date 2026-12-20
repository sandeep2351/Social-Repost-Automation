"""Configuration loader for the daily social video curator."""

import os
from pathlib import Path

from .vpn import load_wg_configs

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = PROJECT_ROOT / ".env"


def load_env_file(path: Path) -> None:
    """Read KEY=VALUE lines into os.environ without overriding existing vars."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _flag(name: str, default: str = "no") -> bool:
    return os.environ.get(name, default).strip().lower() in {"1", "yes", "true", "on"}


def _resolve_path(raw: str, base: Path = PROJECT_ROOT) -> Path:
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = (base / candidate).resolve()
    return candidate


def _resolve_secret(
    env_name: str,
    local_rel: Path,
    shared_dir: Path | None,
    shared_rel: Path,
) -> Path:
    """Resolve a secret file path, falling back to shared youtube-agent-skill secrets if present."""
    raw = os.environ.get(env_name, "").strip()
    if raw:
        candidate = _resolve_path(raw)
        if candidate.exists() or shared_dir is None:
            return candidate
        shared_candidate = shared_dir / shared_rel
        return shared_candidate if shared_candidate.exists() else candidate
    local_candidate = PROJECT_ROOT / local_rel
    if local_candidate.exists() or shared_dir is None:
        return local_candidate
    shared_candidate = shared_dir / shared_rel
    return shared_candidate if shared_candidate.exists() else local_candidate


class Config:
    """Runtime settings for downloading, packaging, and publishing curated videos."""

    def __init__(self) -> None:
        load_env_file(ENV_PATH)

        shared_raw = os.environ.get(
            "SHARED_AUTOMATION_DIR", "../youtube-agent-skill/automation"
        ).strip()
        shared_dir = _resolve_path(shared_raw) if shared_raw else None
        if shared_dir is not None and shared_dir.exists():
            # Reuse Bedrock / shared config locally if not overridden in .env.
            load_env_file(shared_dir / ".env")
        else:
            shared_dir = None

        self.shared_dir = shared_dir
        self.bedrock_token = os.environ.get("AWS_BEARER_TOKEN_BEDROCK", "").strip()
        self.bedrock_region = os.environ.get("BEDROCK_REGION", "ap-southeast-2").strip()
        self.model_metadata = os.environ.get(
            "MODEL_METADATA",
            os.environ.get("MODEL_STORY", "au.anthropic.claude-haiku-4-5-20251001-v1:0"),
        ).strip()
        self.model_title = os.environ.get("MODEL_TITLE", "amazon.nova-micro-v1:0").strip()

        self.client_secret = _resolve_secret(
            "GOOGLE_CLIENT_SECRET",
            Path("secrets/client_secret.json"),
            shared_dir,
            Path("secrets/client_secret.json"),
        )
        self.youtube_token = _resolve_secret(
            "YOUTUBE_TOKEN",
            Path("secrets/youtube_token.json"),
            shared_dir,
            Path("secrets/youtube_token.json"),
        )
        self.drive_token = _resolve_secret(
            "DRIVE_TOKEN",
            Path("secrets/drive_token.json"),
            shared_dir,
            Path("secrets/drive_token.json"),
        )

        self.drive_folder_id = os.environ.get("DRIVE_FOLDER_ID", "").strip()
        self.drive_folder_name = (
            os.environ.get("DRIVE_FOLDER_NAME", "Curated Reposts").strip() or "Curated Reposts"
        )
        self.post_to_drive = _flag("POST_TO_DRIVE", "yes")
        self.post_to_youtube = _flag("POST_TO_YOUTUBE", "yes")
        self.youtube_privacy = os.environ.get("YOUTUBE_PRIVACY", "public").strip().lower()
        self.youtube_category_id = os.environ.get("YOUTUBE_CATEGORY_ID", "22").strip() or "22"

        self.ig_user_id = os.environ.get("IG_USER_ID", "").strip()
        self.ig_access_token = os.environ.get("IG_ACCESS_TOKEN", "").strip()
        post_ig_raw = os.environ.get("POST_TO_INSTAGRAM", "").strip().lower()
        if post_ig_raw:
            self.post_to_instagram = post_ig_raw in {"1", "yes", "true", "on"}
        else:
            self.post_to_instagram = bool(self.ig_user_id and self.ig_access_token)
        self.ig_share_to_feed = _flag("IG_SHARE_TO_FEED", "yes")
        self.ig_youtube_channel_url = (
            os.environ.get("IG_YOUTUBE_CHANNEL_URL", "https://www.youtube.com/@Chinni-Kathalu-3D").strip()
            or "https://www.youtube.com/@Chinni-Kathalu-3D"
        )
        self.ig_graph_version = os.environ.get("IG_GRAPH_VERSION", "v21.0").strip() or "v21.0"

        self.add_watermark = _flag("ADD_WATERMARK", "yes")
        self.watermark_text = os.environ.get("WATERMARK_TEXT", "Chinni Kathalu 3D").strip()
        self.watermark_position = (
            os.environ.get("WATERMARK_POSITION", "top-left").strip().lower() or "top-left"
        )

        self.socialcrawl_api_key = os.environ.get("SOCIALCRAWL_API_KEY", "").strip()
        ig_cookies = os.environ.get("IG_COOKIES_FILE", "").strip()
        yt_cookies = os.environ.get("YT_COOKIES_FILE", "").strip()
        self.ig_cookies_file = _resolve_path(ig_cookies) if ig_cookies else None
        self.yt_cookies_file = _resolve_path(yt_cookies) if yt_cookies else None
        self.yt_cookies_browser = os.environ.get("YT_COOKIES_BROWSER", "").strip()
        self.yt_proxy = os.environ.get("YT_PROXY", "").strip()
        wg_file = os.environ.get("WG_CONFIGS_FILE", "").strip()
        self.wg_configs_file = _resolve_path(wg_file) if wg_file else None
        self.wg_configs_dir = PROJECT_ROOT / "wg_configs"
        self.wg_configs = load_wg_configs(
            raw_env=os.environ.get("WG_CONFIGS", ""),
            configs_file=self.wg_configs_file,
            configs_dir=self.wg_configs_dir,
        )

        self.channels_path = PROJECT_ROOT / "channels.json"
        self.state_dir = PROJECT_ROOT / "state"
        self.history_path = self.state_dir / "posted_history.json"
        self.ig_backfill_history_path = self.state_dir / "ig_backfill_history.json"
        self.drive_folder_state_path = self.state_dir / "drive_folder_id.txt"
        self.output_dir = PROJECT_ROOT / "output"
        self.logs_dir = PROJECT_ROOT / "logs"

    def missing(
        self,
        *,
        need_google: bool,
        need_bedrock: bool = False,
        need_instagram: bool = False,
    ) -> list[str]:
        """Return human-readable configuration gaps that block execution."""
        gaps: list[str] = []
        if need_bedrock and not self.bedrock_token:
            gaps.append("AWS_BEARER_TOKEN_BEDROCK is empty in .env")
        if need_google and not self.client_secret.exists():
            gaps.append(f"Google OAuth client missing at {self.client_secret}")
        if need_google and self.post_to_youtube and not self.youtube_token.exists():
            gaps.append(
                f"YouTube token missing at {self.youtube_token}. Run: python -m curator.run --auth"
            )
        if need_google and self.post_to_drive and not self.drive_token.exists():
            gaps.append(
                f"Drive token missing at {self.drive_token}. Run: python -m curator.run --auth"
            )
        if need_instagram and self.post_to_instagram:
            if not self.ig_user_id:
                gaps.append("IG_USER_ID is empty in .env")
            if not self.ig_access_token:
                gaps.append("IG_ACCESS_TOKEN is empty in .env")
        if self.youtube_privacy not in {"private", "unlisted", "public"}:
            gaps.append("YOUTUBE_PRIVACY must be private, unlisted, or public")
        return gaps
