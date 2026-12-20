"""Backfill existing YouTube Shorts onto Instagram Reels one by one."""

import argparse
import re
import shutil
import sys
import time

from .config import Config
from .history import instagram_synced_youtube_ids, load_history, mark_youtube_instagram_synced
from .metadata import generate_metadata, sanitize_thumbnail_headline
from .publish import (
    build_instagram_caption,
    delete_drive_file,
    ensure_folder,
    make_drive_public_url,
    upload_drive,
    upload_instagram_reel,
    validate_instagram_credentials,
    youtube_thumbnail_url,
)
from .sources import (
    ChannelSource,
    _fetch_youtube_candidates,
    _is_youtube_bot_error,
    download_video_url,
    normalize_channel_url,
)
from .thumbnail import render_instagram_cover
from .vpn import WireGuardRotator


def _shorts_channel_url(raw_url: str) -> str:
    normalized = normalize_channel_url("youtube", raw_url).rstrip("/")
    lowered = normalized.lower()
    if any(lowered.endswith(s) for s in ("/shorts", "/videos", "/streams", "/playlists")):
        return normalized
    return f"{normalized}/shorts"


def _fetch_shorts_list(config: Config, channel_url: str, pool_size: int):
    channel = ChannelSource(
        name="Chinni Kathalu 3D",
        platform="youtube",
        url=_shorts_channel_url(channel_url),
        niche="stories",
        enabled=True,
    )
    if not config.wg_configs:
        return _fetch_youtube_candidates(config, channel, pool_size=pool_size, max_duration=0)

    with WireGuardRotator(config.wg_configs) as vpn:
        vpn.ensure_connected()
        while True:
            try:
                return _fetch_youtube_candidates(
                    config, channel, pool_size=pool_size, max_duration=0
                )
            except Exception as exc:
                if _is_youtube_bot_error(exc) and vpn.rotate():
                    continue
                raise


def _download_with_vpn(config: Config, url: str):
    if not config.wg_configs:
        return download_video_url(config, url)
    with WireGuardRotator(config.wg_configs) as vpn:
        vpn.ensure_connected()
        while True:
            try:
                return download_video_url(config, url)
            except Exception as exc:
                if _is_youtube_bot_error(exc) and vpn.rotate():
                    continue
                raise


def _cover_headline(config: Config, video) -> str:
    ascii_words = re.findall(r"[A-Za-z0-9']+", video.original_title or "")
    if 2 <= len(ascii_words) <= 5:
        return sanitize_thumbnail_headline(video.original_title)
    if config.bedrock_token:
        return generate_metadata(config, video, use_ai=True).thumbnail_headline
    return sanitize_thumbnail_headline(video.original_title, fallback="WATCH THIS STORY")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Publish existing Shorts from your YouTube channel to Instagram Reels one by one "
            "with the same description, tags, thumbnail, and YouTube links."
        )
    )
    parser.add_argument(
        "--channel-url",
        help="YouTube channel or /shorts URL (defaults to IG_YOUTUBE_CHANNEL_URL + /shorts).",
    )
    parser.add_argument("--video-url", help="Publish a single YouTube video/Short URL to Instagram.")
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Maximum number of Shorts to publish in this run (0 = all pending).",
    )
    parser.add_argument(
        "--pool-size",
        type=int,
        default=200,
        help="Maximum number of Shorts to fetch from the YouTube channel (default: 200).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=15.0,
        help="Seconds to pause between consecutive Instagram uploads (default: 15).",
    )
    parser.add_argument(
        "--newest-first",
        action="store_true",
        help="Publish newest Shorts first instead of oldest-first.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Publish even if the YouTube video ID is already recorded as synced to Instagram.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect pending Shorts and print captions/thumbnails without uploading.",
    )
    args = parser.parse_args(argv)

    config = Config()
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        print("ffmpeg and ffprobe are required on PATH.", file=sys.stderr)
        return 1

    if not args.dry_run:
        if not config.ig_user_id or not config.ig_access_token:
            print("Error: IG_USER_ID and IG_ACCESS_TOKEN must be configured in .env.", file=sys.stderr)
            return 1
        ig_errors = validate_instagram_credentials(config)
        if ig_errors:
            for err in ig_errors:
                print(f"Error: {err}", file=sys.stderr)
            return 1

    synced_ids = (
        set()
        if args.force
        else instagram_synced_youtube_ids(config.history_path, config.ig_backfill_history_path)
    )
    existing_drive_ids = {
        str(item["youtube_video_id"]).strip(): str(item["drive_video_id"]).strip()
        for item in load_history(config.history_path)["posted"]
        if isinstance(item, dict) and item.get("youtube_video_id") and item.get("drive_video_id")
    }

    if args.video_url:
        target_urls = [args.video_url.strip()]
    else:
        channel_url = args.channel_url or config.ig_youtube_channel_url
        candidates = _fetch_shorts_list(config, channel_url, pool_size=max(1, args.pool_size))
        if not args.newest_first:
            candidates = list(reversed(candidates))
        pending = [c for c in candidates if c.video_id not in synced_ids]
        print(
            f"Found {len(candidates)} YouTube Shorts on {_shorts_channel_url(channel_url)}; "
            f"{len(pending)} not yet published to Instagram."
        )
        if args.limit > 0:
            pending = pending[: args.limit]
        target_urls = [c.url for c in pending]

    if not target_urls:
        print("Nothing to publish: all fetched YouTube Shorts are already synced to Instagram.")
        return 0

    published = 0
    for idx, yt_url in enumerate(target_urls, start=1):
        print(f"\n[{idx}/{len(target_urls)}] Processing {yt_url}")
        video = _download_with_vpn(config, yt_url)
        try:
            if not args.force and video.video_id in synced_ids:
                print(f"Skipping {video.video_id}: already synced to Instagram.")
                continue

            caption = build_instagram_caption(
                title=video.original_title,
                description=video.original_description,
                tags=video.tags,
                youtube_video_id=video.video_id,
                youtube_channel_url=config.ig_youtube_channel_url,
            )
            kicker = config.watermark_text or "Chinni Kathalu 3D"
            headline = _cover_headline(config, video)
            ig_cover_path = video.file_path.with_suffix(".ig.jpg")
            render_instagram_cover(video.file_path, headline, kicker, ig_cover_path)

            if args.dry_run:
                print(f"Title: {video.original_title}")
                print(f"Cover Headline: {headline} (pill: {kicker})")
                print(f"Tags ({len(video.tags)}): {', '.join(video.tags)}")
                print(f"Rendered Cover: {ig_cover_path}")
                print("--- INSTAGRAM CAPTION ---")
                print(caption)
                ig_cover_path.unlink(missing_ok=True)
                continue

            ig_video_url: str | None = None
            cover_url: str | None = None
            temp_drive_id: str | None = None
            temp_cover_drive_id: str | None = None
            existing_drive_id = existing_drive_ids.get(video.video_id)
            if existing_drive_id:
                try:
                    ig_video_url = make_drive_public_url(config, existing_drive_id)
                except Exception as exc:
                    print(f"Could not reuse Drive file {existing_drive_id} ({exc}); uploading temporary file.")
            if (not ig_video_url or ig_cover_path.exists()) and config.drive_token.exists():
                folder_id = ensure_folder(config)
                if not ig_video_url:
                    temp_drive_id = upload_drive(
                        config,
                        video.file_path,
                        folder_id,
                        remote_name=f"_tmp_ig_{video.video_id}.mp4",
                    )
                    ig_video_url = make_drive_public_url(config, temp_drive_id)
                if ig_cover_path.exists():
                    temp_cover_drive_id = upload_drive(
                        config,
                        ig_cover_path,
                        folder_id,
                        remote_name=f"_tmp_ig_cover_{video.video_id}.jpg",
                    )
                    cover_url = make_drive_public_url(config, temp_cover_drive_id)
            if not cover_url:
                cover_url = youtube_thumbnail_url(video.video_id)

            try:
                media_id, permalink = upload_instagram_reel(
                    config,
                    video.file_path,
                    caption,
                    video_url=ig_video_url,
                    cover_url=cover_url,
                )
            except Exception as exc:
                msg_low = str(exc).lower()
                if "request limit reached" in msg_low or '"code":4' in msg_low:
                    print(
                        f"\nInstagram API rate limit reached after publishing {published} Short(s) in this run ({exc}). "
                        "Progress has been saved; re-run this script after ~1 hour (or next day if daily quota) to resume."
                    )
                    return 0
                raise
            finally:
                ig_cover_path.unlink(missing_ok=True)
                for tmp_id in (temp_drive_id, temp_cover_drive_id):
                    if tmp_id:
                        try:
                            delete_drive_file(config, tmp_id)
                        except Exception as exc:
                            print(f"Warning: could not delete temp Drive file {tmp_id}: {exc}")
            mark_youtube_instagram_synced(
                config.history_path,
                config.ig_backfill_history_path,
                youtube_video_id=video.video_id,
                instagram_media_id=media_id,
                title=video.original_title,
                youtube_url=video.source_url,
                permalink=permalink,
            )
            synced_ids.add(video.video_id)
            published += 1
            print(f"Published to Instagram: {permalink or media_id}")

            if idx < len(target_urls) and args.delay > 0:
                time.sleep(args.delay)
        finally:
            video.file_path.unlink(missing_ok=True)

    print(f"\nDone. Published {published} Short(s) to Instagram.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
