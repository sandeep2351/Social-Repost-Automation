"""CLI entry point for the daily social video curator."""

import argparse
from contextlib import contextmanager
from datetime import datetime
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time
from urllib.parse import urlparse

import requests

from .config import PROJECT_ROOT, Config
from .google_auth import connect_all, validate_credentials
from .history import posted_keys, recent_platform_counts, record_post
from .metadata import generate_metadata
from .publish import (
    build_instagram_caption,
    delete_drive_file,
    ensure_folder,
    make_drive_public_url,
    upload_drive,
    upload_instagram_reel,
    upload_youtube,
    validate_instagram_credentials,
    youtube_thumbnail_url,
)
from .schedule import install as install_schedule, remove as remove_schedule
from .sources import (
    _is_youtube_bot_error,
    download_video_url,
    infer_platform,
    load_channels,
    pick_and_download,
)
from .thumbnail import render_instagram_cover, render_thumbnail
from .vpn import WireGuardRotator
from .watermark import apply_watermark



# ============================================================
# WATERMARK REMOVAL GATEWAY
# ============================================================

WATERMARK_CHANNELS = {
    "blazing owl telugu",
    "storynungs",
}
_GATEWAY_DIR = PROJECT_ROOT / "watermarl-removal-gateway"


def _is_local_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"}


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _gateway_healthy(gateway_url: str, timeout: float = 2.0) -> bool:
    try:
        resp = requests.get(f"{gateway_url}/health", timeout=timeout)
        return resp.status_code == 200
    except requests.RequestException:
        return False


@contextmanager
def _ensure_gateway_url(configured_url: str):
    """Yield a reachable gateway base URL, starting the local gateway if needed."""
    if _gateway_healthy(configured_url):
        yield configured_url
        return

    gateway_script = _GATEWAY_DIR / "gateway.py"
    if not _is_local_url(configured_url) or not gateway_script.exists():
        yield configured_url
        return

    port = _free_local_port()
    local_url = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "gateway:app",
            "--app-dir",
            str(_GATEWAY_DIR),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                stderr = proc.stderr.read().strip() if proc.stderr else ""
                raise RuntimeError(f"Local watermark gateway exited early: {stderr}")
            if _gateway_healthy(local_url, timeout=1.0):
                break
            time.sleep(0.25)
        else:
            raise RuntimeError("Timed out waiting for local watermark gateway to start")
        yield local_url
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        if proc.stderr:
            proc.stderr.close()


def remove_watermark_if_required(video) -> None:
    channel_name = video.channel_name.strip().lower()

    if channel_name not in WATERMARK_CHANNELS:
        print(f"Skipping watermark removal for: {video.channel_name}")
        return

    configured_url = os.getenv(
        "WATERMARK_GATEWAY_URL",
        "http://localhost:8000",
    ).rstrip("/")

    gateway_api_key = os.getenv("GATEWAY_API_KEY", "")

    print(f"Calling watermark gateway for: {video.channel_name}")

    temp_path = video.file_path.with_name(
        video.file_path.stem + ".processed" + video.file_path.suffix
    )
    try:
        with _ensure_gateway_url(configured_url) as gateway_url:
            mime_type = (
                "video/quicktime"
                if video.file_path.suffix.lower() == ".mov"
                else "video/mp4"
            )
            form_data = {"source_url": video.source_url} if video.source_url else {}
            with open(video.file_path, "rb") as file:
                response = requests.post(
                    f"{gateway_url}/api/v1/remove-watermark",
                    files={
                        "video": (
                            video.file_path.name,
                            file,
                            mime_type,
                        )
                    },
                    data=form_data,
                    headers={
                        "x-gateway-key": gateway_api_key,
                    },
                    timeout=(30, 600),
                )

        response.raise_for_status()

        removed = response.headers.get("X-Watermark-Removed", "false").lower() == "true"
        provider = response.headers.get("X-Provider", "unknown")
        failures = response.headers.get("X-Watermark-Failures", "")

        if removed and response.content:
            temp_path.write_bytes(response.content)
            os.replace(temp_path, video.file_path)
            print(f"Watermark removed successfully ({provider}): {video.file_path}")
        else:
            detail = f" ({failures})" if failures else ""
            print(f"Watermark removal unsuccessful{detail}. Keeping original video.")

    except Exception as exc:
        temp_path.unlink(missing_ok=True)
        print(
            f"Watermark gateway failed: {exc}. "
            "Continuing with original video."
        )

def _safe_filename(name: str, fallback: str = "video") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._ -]+", "", name).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)[:80]
    return cleaned or fallback


def _run_check(config: Config) -> int:
    print("Checking configuration...")
    print(f"- ffmpeg: {shutil.which('ffmpeg') or 'MISSING'}")
    print(f"- ffprobe: {shutil.which('ffprobe') or 'MISSING'}")
    print(f"- Bedrock token: {'configured' if config.bedrock_token else 'MISSING (will use fallback text)'}")
    print(f"- SocialCrawl API key: {'configured' if config.socialcrawl_api_key else 'not set (Instagram uses yt-dlp/cookies fallback)'}")
    print(f"- WireGuard VPN profiles: {len(config.wg_configs)}")
    print(f"- Google client secret: {config.client_secret} ({'exists' if config.client_secret.exists() else 'MISSING'})")
    print(f"- YouTube token: {config.youtube_token} ({'exists' if config.youtube_token.exists() else 'MISSING'})")
    print(f"- Drive token: {config.drive_token} ({'exists' if config.drive_token.exists() else 'MISSING'})")
    print(f"- Post to Drive: {config.post_to_drive}")
    print(f"- Post to YouTube: {config.post_to_youtube} (privacy={config.youtube_privacy})")
    print(
        f"- Post to Instagram: {config.post_to_instagram} "
        f"(user_id={config.ig_user_id or 'unset'}, share_to_feed={config.ig_share_to_feed})"
    )
    wm_status = f"{config.watermark_text} ({config.watermark_position})" if config.add_watermark and config.watermark_text else "disabled"
    print(f"- Watermark overlay: {wm_status}")

    try:
        selection, channels = load_channels(config)
        weights = selection.get("platform_weights") or {"youtube": 14, "instagram": 6}
        combine_parts = bool(selection.get("combine_parts", False))
        counts = recent_platform_counts(config.history_path)
        print(f"- Platform priority weights (per 20): {weights} (current cycle: {counts})")
        print(f"- Multi-part mode: {'merge into single video' if combine_parts else 'upload all parts separately in same run'}")
        print(f"- Enabled channels: {len(channels)}")
        for ch in channels:
            print(f"    * [{ch.platform}] {ch.name} -> {ch.url}")
    except Exception as exc:
        print(f"- Channels error: {exc}")
        return 1

    gaps = config.missing(
        need_google=config.post_to_drive or config.post_to_youtube,
        need_instagram=config.post_to_instagram,
    )
    if gaps:
        print("Configuration gaps:")
        for gap in gaps:
            print(f"  - {gap}")
        return 1
    if not channels:
        print("Warning: 0 enabled channels in channels.json. Add channels and set enabled: true.")
        return 1
    print("All checks passed.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Randomly pick a public YouTube/Instagram channel, download a video, package it, and upload to Drive & YouTube."
    )
    parser.add_argument("--check", action="store_true", help="Verify tools, tokens, and channels.")
    parser.add_argument("--auth", action="store_true", help="Run Google OAuth sign-in for YouTube and Drive.")
    parser.add_argument("--schedule", action="store_true", help="Install macOS LaunchAgent (10:00 and 18:00 local time).")
    parser.add_argument("--unschedule", action="store_true", help="Remove macOS LaunchAgent.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Download and generate title/description/thumbnail locally without uploading or updating history.",
    )
    parser.add_argument("--url", help="Download and package a specific YouTube or Instagram video URL.")
    parser.add_argument("--platform", choices=["youtube", "instagram"], help="Filter channel selection to one platform.")
    parser.add_argument("--count", type=int, default=1, help="Number of uploads to process in this run (default: 1).")
    parser.add_argument("--no-ai", action="store_true", help="Skip Amazon Bedrock and use source metadata fallback.")
    args = parser.parse_args(argv)

    config = Config()

    if args.auth:
        connect_all(config)
        return 0

    if args.schedule:
        install_schedule()
        return 0

    if args.unschedule:
        remove_schedule()
        return 0

    if args.check:
        return _run_check(config)

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        print("ffmpeg and ffprobe are required on PATH.", file=sys.stderr)
        return 1

    need_google = (not args.dry_run) and (config.post_to_drive or config.post_to_youtube)
    need_instagram = (not args.dry_run) and config.post_to_instagram
    gaps = config.missing(need_google=need_google, need_instagram=need_instagram)
    if gaps:
        for gap in gaps:
            print(f"Error: {gap}", file=sys.stderr)
        return 1
    if need_google:
        auth_errors = validate_credentials(config)
        if auth_errors:
            for err in auth_errors:
                print(f"Error: {err}", file=sys.stderr)
            return 1
    if need_instagram and not need_google:
        ig_errors = validate_instagram_credentials(config)
        if ig_errors:
            for err in ig_errors:
                print(f"Error: {err}", file=sys.stderr)
            return 1

    known_keys = posted_keys(config.history_path)
    run_count = 1 if args.url else max(1, args.count)

    for run_idx in range(run_count):
        if run_count > 1:
            print(f"\n=== Upload {run_idx + 1} of {run_count} ===")

        if args.url:
            if infer_platform(args.url) == "youtube" and config.wg_configs:
                with WireGuardRotator(config.wg_configs) as vpn:
                    vpn.ensure_connected()
                    while True:
                        try:
                            videos = [download_video_url(config, args.url)]
                            break
                        except Exception as exc:
                            if _is_youtube_bot_error(exc) and vpn.rotate():
                                continue
                            raise
            else:
                videos = [download_video_url(config, args.url)]
        else:
            videos = pick_and_download(
                config,
                known_keys,
                platform_filter=args.platform,
                platform_counts=recent_platform_counts(config.history_path),
            )

        for video in videos:
            print(f"Downloaded: {video.file_path} ({video.channel_name} / {video.platform})")

            # Remove watermark only for the selected channels (disabled for now)
            # remove_watermark_if_required(video)

            if config.add_watermark and config.watermark_text:
                apply_watermark(
                    video.file_path,
                    config.watermark_text,
                    position=config.watermark_position,
                )
                print(
                    f"Added watermark ({config.watermark_text!r}, {config.watermark_position}): {video.file_path}"
                )

            metadata = generate_metadata(config, video, use_ai=not args.no_ai)
            print(f"Title ({metadata.model_used}): {metadata.title}")
            print(f"Thumbnail headline: {metadata.thumbnail_headline}")

            thumb_path = video.file_path.with_suffix(".thumb.jpg")
            kicker = config.watermark_text or "Chinni Kathalu 3D"
            render_thumbnail(video.file_path, metadata.thumbnail_headline, kicker, thumb_path)
            print(f"Thumbnail rendered: {thumb_path}")
            ig_cover_path = video.file_path.with_suffix(".ig.jpg")
            if config.post_to_instagram:
                render_instagram_cover(
                    video.file_path, metadata.thumbnail_headline, kicker, ig_cover_path
                )
                print(f"Instagram vertical cover rendered: {ig_cover_path}")

            if args.dry_run:
                print("\n--- DRY RUN DESCRIPTION ---")
                print(metadata.description)
                print(f"Tags: {', '.join(metadata.tags)}")
                print("Dry run complete. Nothing was uploaded or added to posted_history.json.")
                continue

            date_stamp = datetime.now().strftime("%Y-%m-%d")
            base_name = _safe_filename(metadata.title, fallback=video.video_id)

            drive_video_id: str | None = None
            drive_thumb_id: str | None = None
            if config.post_to_drive:
                folder_id = ensure_folder(config)
                drive_video_id = upload_drive(
                    config,
                    video.file_path,
                    folder_id,
                    remote_name=f"{date_stamp}_{base_name}.mp4",
                )
                drive_thumb_id = upload_drive(
                    config,
                    thumb_path,
                    folder_id,
                    remote_name=f"{date_stamp}_{base_name}_thumb.jpg",
                )
                print(f"Uploaded to Google Drive: video_id={drive_video_id}, thumb_id={drive_thumb_id}")

            youtube_video_id: str | None = None
            if config.post_to_youtube:
                youtube_video_id = upload_youtube(config, video.file_path, thumb_path, metadata)
                print(f"Uploaded to YouTube: https://www.youtube.com/watch?v={youtube_video_id}")

            part_keys = video.part_keys or [video.history_key]
            instagram_media_id: str | None = None
            ig_error: Exception | None = None
            if config.post_to_instagram:
                temp_ig_cover_id: str | None = None
                try:
                    ig_errors = validate_instagram_credentials(config)
                    if ig_errors:
                        raise RuntimeError("; ".join(ig_errors))
                    ig_caption = build_instagram_caption(
                        title=metadata.title,
                        description=metadata.description,
                        tags=metadata.tags,
                        youtube_video_id=youtube_video_id,
                        youtube_channel_url=config.ig_youtube_channel_url,
                    )
                    cover_url: str | None = None
                    ig_video_url: str | None = None
                    if drive_video_id:
                        try:
                            ig_video_url = make_drive_public_url(config, drive_video_id)
                        except Exception as exc:
                            print(f"Could not make Drive video public ({exc}); falling back to resumable upload.")
                    if ig_cover_path.exists() and config.drive_token.exists():
                        try:
                            ig_folder_id = ensure_folder(config)
                            temp_ig_cover_id = upload_drive(
                                config,
                                ig_cover_path,
                                ig_folder_id,
                                remote_name=f"_tmp_ig_cover_{date_stamp}_{base_name}.jpg",
                            )
                            cover_url = make_drive_public_url(config, temp_ig_cover_id)
                        except Exception as exc:
                            print(f"Could not upload vertical Instagram cover ({exc}); checking fallbacks.")
                    if not cover_url and drive_thumb_id:
                        try:
                            cover_url = make_drive_public_url(config, drive_thumb_id)
                        except Exception as exc:
                            print(f"Could not make Drive thumbnail public ({exc}); checking YouTube thumbnail.")
                    if not cover_url and youtube_video_id:
                        cover_url = youtube_thumbnail_url(youtube_video_id)
                    instagram_media_id, ig_permalink = upload_instagram_reel(
                        config,
                        video.file_path,
                        ig_caption,
                        video_url=ig_video_url,
                        cover_url=cover_url,
                    )
                    print(f"Uploaded to Instagram: {ig_permalink or instagram_media_id}")
                except Exception as exc:
                    ig_error = exc
                finally:
                    if temp_ig_cover_id:
                        try:
                            delete_drive_file(config, temp_ig_cover_id)
                        except Exception:
                            pass
                    ig_cover_path.unlink(missing_ok=True)

            record_post(
                config.history_path,
                key=video.history_key,
                platform=video.platform,
                channel_name=video.channel_name,
                source_url=video.source_url,
                title=metadata.title,
                drive_video_id=drive_video_id,
                drive_thumb_id=drive_thumb_id,
                youtube_video_id=youtube_video_id,
                instagram_media_id=instagram_media_id,
                part_keys=part_keys,
            )
            known_keys.update(part_keys)
            print(f"Recorded {', '.join(part_keys)} in {config.history_path}")
            if ig_error is not None:
                raise ig_error
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
