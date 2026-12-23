"""Discover and download public YouTube and Instagram videos."""

from dataclasses import dataclass, field
import http.cookiejar
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlparse, urlunparse

import yt_dlp

from .config import Config
from .vpn import WireGuardRotator


@dataclass
class ChannelSource:
    name: str
    platform: str  # "youtube" or "instagram"
    url: str
    niche: str = ""
    enabled: bool = True


@dataclass
class CandidateVideo:
    platform: str
    video_id: str
    url: str
    title: str
    description: str
    uploader: str
    duration: float | None
    channel: ChannelSource
    direct_media_url: str = ""


@dataclass
class DownloadedVideo:
    platform: str
    video_id: str
    source_url: str
    channel_name: str
    channel_url: str
    niche: str
    original_title: str
    original_description: str
    uploader: str
    duration: float | None
    tags: list[str] = field(default_factory=list)
    file_path: Path = Path()
    part_keys: list[str] = field(default_factory=list)
    part_urls: list[str] = field(default_factory=list)

    @property
    def history_key(self) -> str:
        return f"{self.platform}:{self.video_id}"


def load_channels(config: Config, *, platform_filter: str | None = None) -> tuple[dict, list[ChannelSource]]:
    """Load selection rules and enabled channels from channels.json."""
    if not config.channels_path.exists():
        raise FileNotFoundError(f"Missing channels config at {config.channels_path}")
    raw = json.loads(config.channels_path.read_text(encoding="utf-8"))
    selection = raw.get("selection") or {}
    channels: list[ChannelSource] = []
    for item in raw.get("channels") or []:
        if not isinstance(item, dict):
            continue
        if not item.get("enabled", True):
            continue
        platform = str(item.get("platform", "")).strip().lower()
        url = normalize_channel_url(platform, str(item.get("url", "")).strip())
        if platform not in {"youtube", "instagram"} or not url:
            continue
        if platform_filter and platform != platform_filter.lower():
            continue
        channels.append(
            ChannelSource(
                name=str(item.get("name") or url).strip(),
                platform=platform,
                url=url,
                niche=str(item.get("niche") or "").strip(),
                enabled=True,
            )
        )
    return selection, channels


def normalize_channel_url(platform: str, raw_url: str) -> str:
    """Allow either full URLs or @handles in channels.json and strip tracking query params."""
    if not raw_url:
        return ""
    if raw_url.startswith("http://") or raw_url.startswith("https://"):
        parsed = urlparse(raw_url)
        # Keep query string only for playlist URLs (?list=...).
        query = parsed.query if "list=" in parsed.query else ""
        path = parsed.path.rstrip("/")
        if platform == "youtube" and path.lower().endswith("/featured"):
            path = path[: -len("/featured")]
        cleaned = urlunparse((parsed.scheme, parsed.netloc, path, "", query, ""))
        return cleaned.rstrip("/")
    handle = raw_url.lstrip("@").strip("/")
    if platform == "youtube":
        return f"https://www.youtube.com/@{handle}"
    if platform == "instagram":
        return f"https://www.instagram.com/{handle}/"
    return raw_url


def infer_platform(url: str) -> str:
    host = urlparse(url).netloc.lower()
    if "instagram.com" in host:
        return "instagram"
    if "youtube.com" in host or "youtu.be" in host:
        return "youtube"
    raise ValueError(f"Unsupported platform URL: {url}")


def _ydl_base_opts(config: Config, platform: str) -> dict:
    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "retries": 3,
        "socket_timeout": 30,
    }
    if platform == "youtube":
        if shutil.which("deno"):
            opts["js_runtimes"] = {"deno": {}}
        elif shutil.which("node"):
            opts["js_runtimes"] = {"node": {}}
        if config.yt_proxy:
            opts["proxy"] = config.yt_proxy
    cookie_file = config.ig_cookies_file if platform == "instagram" else config.yt_cookies_file
    if cookie_file and cookie_file.exists():
        opts["cookiefile"] = str(cookie_file)
    elif platform == "youtube" and config.yt_cookies_browser:
        opts["cookiesfrombrowser"] = (config.yt_cookies_browser,)
    return opts


def _youtube_feed_urls(channel_url: str) -> list[str]:
    lowered = channel_url.rstrip("/").lower()
    if any(lowered.endswith(suffix) for suffix in ("/videos", "/shorts", "/streams", "/playlists")):
        return [channel_url]
    if "list=" in lowered:
        return [channel_url]
    base = channel_url.rstrip("/")
    return [f"{base}/videos", f"{base}/shorts"]


def _flatten_entries(info: dict | None) -> list[dict]:
    """Recursively unwrap yt-dlp playlist/tab dicts into video entries."""
    if not info or not isinstance(info, dict):
        return []
    entries = info.get("entries")
    if not entries:
        return [info] if info.get("id") else []
    collected: list[dict] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("entries"):
            collected.extend(_flatten_entries(entry))
        elif entry.get("id"):
            collected.append(entry)
    return collected


def _fetch_youtube_candidates(
    config: Config, channel: ChannelSource, pool_size: int, max_duration: int
) -> list[CandidateVideo]:
    opts = _ydl_base_opts(config, "youtube")
    opts.update({"extract_flat": True, "playlistend": pool_size})
    candidates: list[CandidateVideo] = []
    seen_ids: set[str] = set()

    with yt_dlp.YoutubeDL(opts) as ydl:
        for feed_url in _youtube_feed_urls(channel.url):
            try:
                info = ydl.extract_info(feed_url, download=False)
            except Exception:
                continue
            for entry in _flatten_entries(info):
                vid = str(entry.get("id") or "").strip()
                if not vid or vid in seen_ids:
                    continue
                if entry.get("live_status") in {"is_live", "is_upcoming"}:
                    continue
                duration = entry.get("duration")
                if max_duration > 0 and isinstance(duration, (int, float)) and duration > max_duration:
                    continue
                seen_ids.add(vid)
                video_url = str(entry.get("webpage_url") or entry.get("url") or "").strip()
                if not video_url.startswith("http"):
                    video_url = f"https://www.youtube.com/watch?v={vid}"
                candidates.append(
                    CandidateVideo(
                        platform="youtube",
                        video_id=vid,
                        url=video_url,
                        title=str(entry.get("title") or "").strip(),
                        description=str(entry.get("description") or "").strip(),
                        uploader=str(entry.get("uploader") or entry.get("channel") or channel.name).strip(),
                        duration=float(duration) if isinstance(duration, (int, float)) else None,
                        channel=channel,
                    )
                )
    return candidates[:pool_size]


def _instagram_username(channel_url: str) -> str:
    path = urlparse(channel_url).path.strip("/")
    if not path:
        return ""
    return path.split("/")[0]


def _fetch_instagram_web_fallback(
    config: Config, channel: ChannelSource, pool_size: int
) -> list[CandidateVideo]:
    """Fallback for public Instagram profiles via web_profile_info (uses IG_COOKIES_FILE if set)."""
    username = _instagram_username(channel.url)
    if not username:
        return []
    api_url = f"https://www.instagram.com/api/v1/users/web_profile_info/?username={username}"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "x-ig-app-id": "936619743392459",
        "Accept": "application/json",
        "Referer": f"https://www.instagram.com/{username}/",
    }
    opener = urllib.request.build_opener()
    if config.ig_cookies_file and config.ig_cookies_file.exists():
        jar = http.cookiejar.MozillaCookieJar(str(config.ig_cookies_file))
        jar.load(ignore_discard=True, ignore_expires=True)
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        for cookie in jar:
            if cookie.name == "csrftoken" and "instagram.com" in cookie.domain:
                headers["x-csrftoken"] = cookie.value
                break

    req = urllib.request.Request(api_url, headers=headers)
    try:
        with opener.open(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError):
        return []

    user = (payload.get("data") or {}).get("user") or {}
    edges = ((user.get("edge_owner_to_timeline_media") or {}).get("edges")) or []
    candidates: list[CandidateVideo] = []
    for edge in edges:
        node = edge.get("node") or {}
        if not node.get("is_video"):
            continue
        shortcode = str(node.get("shortcode") or "").strip()
        if not shortcode:
            continue
        caption_edges = ((node.get("edge_media_to_caption") or {}).get("edges")) or []
        caption = ""
        if caption_edges:
            caption = str(((caption_edges[0] or {}).get("node") or {}).get("text") or "").strip()
        duration = node.get("video_duration")
        candidates.append(
            CandidateVideo(
                platform="instagram",
                video_id=shortcode,
                url=f"https://www.instagram.com/reel/{shortcode}/",
                title=(caption.splitlines()[0][:80] if caption else f"{channel.name} Reel"),
                description=caption,
                uploader=username,
                duration=float(duration) if isinstance(duration, (int, float)) else None,
                channel=channel,
            )
        )
        if len(candidates) >= pool_size:
            break
    return candidates


def _extract_shortcode(post_url: str, fallback_id: str) -> str:
    match = re.search(r"/(?:reel|p|tv)/([A-Za-z0-9_-]+)", post_url or "")
    if match:
        return match.group(1)
    return fallback_id


def parse_socialcrawl_instagram_items(
    payload: dict,
    channel: ChannelSource,
    pool_size: int = 15,
    max_duration: int = 0,
) -> list[CandidateVideo]:
    """Parse SocialCrawl /v1/instagram/profile/reels or /profile/posts response into candidates."""
    data = payload.get("data") or {}
    items = data.get("items") or []
    username = _instagram_username(channel.url) or channel.name
    candidates: list[CandidateVideo] = []
    seen_ids: set[str] = set()

    for entry in items:
        if not isinstance(entry, dict):
            continue
        post = entry.get("post") if isinstance(entry.get("post"), dict) else entry
        post_url = str(post.get("url") or "").strip()
        raw_id = str(post.get("id") or "").strip()
        vid = _extract_shortcode(post_url, raw_id)
        if not vid or vid in seen_ids:
            continue

        content = post.get("content") if isinstance(post.get("content"), dict) else {}
        media_urls = content.get("media_urls")
        direct_url = ""
        if isinstance(media_urls, str) and ".mp4" in media_urls:
            direct_url = media_urls.strip()
        elif isinstance(media_urls, list):
            for u in media_urls:
                if isinstance(u, str) and ".mp4" in u:
                    direct_url = u.strip()
                    break

        if not direct_url and "/reel/" not in post_url:
            continue

        duration = post.get("duration") or post.get("video_duration")
        if max_duration > 0 and isinstance(duration, (int, float)) and duration > max_duration:
            continue

        caption = str(content.get("text") or "").strip()
        first_line = caption.splitlines()[0].strip() if caption else ""
        title = first_line[:90] if first_line else f"{channel.name} Reel"
        seen_ids.add(vid)
        candidates.append(
            CandidateVideo(
                platform="instagram",
                video_id=vid,
                url=post_url or f"https://www.instagram.com/reel/{vid}/",
                title=title,
                description=caption,
                uploader=username,
                duration=float(duration) if isinstance(duration, (int, float)) else None,
                channel=channel,
                direct_media_url=direct_url,
            )
        )
        if len(candidates) >= pool_size:
            break
    return candidates


def _fetch_instagram_socialcrawl(
    config: Config, channel: ChannelSource, pool_size: int, max_duration: int
) -> list[CandidateVideo]:
    """Fetch public Instagram Reels using SocialCrawl API (no cookies required)."""
    username = _instagram_username(channel.url)
    if not username or not config.socialcrawl_api_key:
        return []

    for endpoint in (
        f"https://www.socialcrawl.dev/v1/instagram/profile/reels?handle={username}",
        f"https://www.socialcrawl.dev/v1/instagram/profile/posts?handle={username}",
    ):
        req = urllib.request.Request(
            endpoint,
            headers={
                "x-api-key": config.socialcrawl_api_key,
                "Accept": "application/json",
                "User-Agent": "social-repost-automation/1.0",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError) as exc:
            print(f"SocialCrawl lookup failed for {username} ({endpoint}): {exc}")
            continue
        candidates = parse_socialcrawl_instagram_items(
            payload, channel, pool_size=pool_size, max_duration=max_duration
        )
        if candidates:
            return candidates
    return []


def _fetch_instagram_candidates(
    config: Config, channel: ChannelSource, pool_size: int, max_duration: int
) -> list[CandidateVideo]:
    if config.socialcrawl_api_key:
        candidates = _fetch_instagram_socialcrawl(config, channel, pool_size, max_duration)
        if candidates:
            return candidates

    opts = _ydl_base_opts(config, "instagram")
    opts.update({"extract_flat": True, "playlistend": pool_size})
    candidates: list[CandidateVideo] = []
    seen_ids: set[str] = set()

    feed_urls = [channel.url]
    if not channel.url.rstrip("/").endswith("/reels"):
        feed_urls.insert(0, f"{channel.url.rstrip('/')}/reels/")

    with yt_dlp.YoutubeDL(opts) as ydl:
        for feed_url in feed_urls:
            try:
                info = ydl.extract_info(feed_url, download=False)
            except Exception:
                continue
            for entry in _flatten_entries(info):
                vid = str(entry.get("id") or "").strip()
                if not vid or vid in seen_ids:
                    continue
                duration = entry.get("duration")
                if max_duration > 0 and isinstance(duration, (int, float)) and duration > max_duration:
                    continue
                seen_ids.add(vid)
                video_url = str(entry.get("webpage_url") or entry.get("url") or "").strip()
                if not video_url.startswith("http"):
                    video_url = f"https://www.instagram.com/reel/{vid}/"
                candidates.append(
                    CandidateVideo(
                        platform="instagram",
                        video_id=vid,
                        url=video_url,
                        title=str(entry.get("title") or "").strip(),
                        description=str(entry.get("description") or "").strip(),
                        uploader=str(entry.get("uploader") or channel.name).strip(),
                        duration=float(duration) if isinstance(duration, (int, float)) else None,
                        channel=channel,
                    )
                )
            if candidates:
                break

    if not candidates:
        candidates = _fetch_instagram_web_fallback(config, channel, pool_size)
        if max_duration > 0:
            candidates = [
                c for c in candidates if c.duration is None or c.duration <= max_duration
            ]
    if not candidates and not (config.ig_cookies_file and config.ig_cookies_file.exists()):
        print(
            f"Note: {channel.name} returned no public reels anonymously. "
            "Instagram profile feeds usually require IG_COOKIES_FILE (or IG_COOKIES_TXT in GitHub Secrets)."
        )
    return candidates[:pool_size]


def fetch_channel_candidates(
    config: Config, channel: ChannelSource, pool_size: int = 15, max_duration: int = 0
) -> list[CandidateVideo]:
    if channel.platform == "youtube":
        return _fetch_youtube_candidates(config, channel, pool_size, max_duration)
    if channel.platform == "instagram":
        return _fetch_instagram_candidates(config, channel, pool_size, max_duration)
    raise ValueError(f"Unsupported platform: {channel.platform}")


def _sanitize_stem(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", value).strip("_")
    return cleaned or "video"


def _socialcrawl_get(config: Config, path: str) -> dict:
    req = urllib.request.Request(
        f"https://www.socialcrawl.dev{path}",
        headers={
            "x-api-key": config.socialcrawl_api_key,
            "Accept": "application/json",
            "User-Agent": "social-repost-automation/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _stream_to_file(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=90) as resp, dest.open("wb") as handle:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            handle.write(chunk)
    if not dest.exists() or dest.stat().st_size == 0:
        raise FileNotFoundError(f"Downloaded stream file is missing or empty: {dest}")
    return dest


def _select_youtube_streams(video_items: list[dict]) -> tuple[str, str]:
    """Return (best_h264_video_url, muxed_mp4_url) from SocialCrawl youtube/video/files."""
    muxed_url = ""
    best_video_url = ""
    best_score = -1

    for item in video_items:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        mime = str(item.get("mimeType") or "").lower()
        height = int(item.get("height") or 0)
        bitrate = int(item.get("bitrate") or 0)
        is_mp4 = "video/mp4" in mime
        has_audio = "mp4a" in mime or item.get("audioQuality") is not None
        if is_mp4 and has_audio and not muxed_url:
            muxed_url = str(item["url"])
        if is_mp4 and not has_audio:
            codec_bonus = 2000 if "avc1" in mime else 0
            score = codec_bonus + min(height, 1920) * 10 + min(bitrate // 100000, 9)
            if score > best_score:
                best_score = score
                best_video_url = str(item["url"])

    return best_video_url, muxed_url


def _select_audio_stream(audio_items: list[dict]) -> str:
    best_url = ""
    best_score = -1
    for item in audio_items:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        mime = str(item.get("mimeType") or "").lower()
        bitrate = int(item.get("bitrate") or 0)
        score = (1000000 if "audio/mp4" in mime else 0) + bitrate
        if score > best_score:
            best_score = score
            best_url = str(item["url"])
    return best_url


def _extract_youtube_id(url: str) -> str:
    match = re.search(r"(?:v=|/shorts/|youtu\.be/|/embed/)([A-Za-z0-9_-]{11})", url or "")
    return match.group(1) if match else _sanitize_stem(url)


def _download_youtube_socialcrawl(
    config: Config,
    url: str,
    *,
    channel: ChannelSource | None = None,
    candidate: CandidateVideo | None = None,
    output_dir: Path | None = None,
) -> DownloadedVideo:
    """Single-shot SocialCrawl YouTube fallback: tries 1080p+audio (10 cr) or muxed itag=18 (5 cr)."""
    target_dir = output_dir or config.output_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    vid = candidate.video_id if candidate else _extract_youtube_id(url)
    canonical_url = f"https://www.youtube.com/watch?v={vid}"
    encoded = urllib.parse.quote(canonical_url, safe="")

    files_resp = _socialcrawl_get(config, f"/v1/youtube/video/files?url={encoded}")
    video_items = (files_resp.get("data") or {}).get("items") or []
    v_url, muxed_url = _select_youtube_streams(video_items)
    final_path = target_dir / f"youtube_{_sanitize_stem(vid)}.mp4"

    downloaded = False
    if v_url:
        tmp_v = target_dir / f"youtube_{_sanitize_stem(vid)}.video.tmp"
        tmp_a = target_dir / f"youtube_{_sanitize_stem(vid)}.audio.tmp"
        try:
            _stream_to_file(v_url, tmp_v)
            # Only spend 5 credits on /video/audio if video stream actually downloaded.
            audio_resp = _socialcrawl_get(config, f"/v1/youtube/video/audio?url={encoded}")
            a_url = _select_audio_stream((audio_resp.get("data") or {}).get("items") or [])
            if a_url:
                _stream_to_file(a_url, tmp_a)
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-i",
                        str(tmp_v),
                        "-i",
                        str(tmp_a),
                        "-c:v",
                        "copy",
                        "-c:a",
                        "aac",
                        "-movflags",
                        "+faststart",
                        str(final_path),
                    ],
                    capture_output=True,
                    check=True,
                )
                downloaded = final_path.exists() and final_path.stat().st_size > 0
        except Exception as exc:
            print(f"SocialCrawl 1080p stream failed ({exc}); trying muxed MP4 fallback...")
        finally:
            tmp_v.unlink(missing_ok=True)
            tmp_a.unlink(missing_ok=True)

    if not downloaded and muxed_url:
        _stream_to_file(muxed_url, final_path)
        downloaded = final_path.exists() and final_path.stat().st_size > 0

    if not downloaded:
        raise RuntimeError(f"SocialCrawl could not download YouTube streams for {canonical_url}")

    ch_name = channel.name if channel else (candidate.uploader if candidate else "YouTube")
    ch_url = channel.url if channel else canonical_url
    niche = channel.niche if channel else ""
    title = candidate.title if candidate else ""
    description = candidate.description if candidate else ""
    hashtags = re.findall(r"#([A-Za-z0-9_]+)", f"{title} {description}")
    tags = list(dict.fromkeys(hashtags))[:15]

    return DownloadedVideo(
        platform="youtube",
        video_id=vid,
        source_url=canonical_url,
        channel_name=ch_name,
        channel_url=ch_url,
        niche=niche,
        original_title=title,
        original_description=description,
        uploader=(candidate.uploader if candidate else ch_name),
        duration=(candidate.duration if candidate else None),
        tags=tags,
        file_path=final_path,
    )


def _is_youtube_bot_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "confirm you" in msg and "bot" in msg


def _should_retry_youtube_download(exc: Exception) -> bool:
    msg = str(exc).lower()
    return _is_youtube_bot_error(exc) or "content isn't available" in msg or "content isn\u2019t available" in msg


def _extract_ydl_video(opts: dict, url: str) -> tuple[dict, Path]:
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if not info:
            raise RuntimeError(f"yt-dlp returned no metadata for {url}")
        if info.get("entries"):
            info = next((e for e in info["entries"] if e), None)
            if not info:
                raise RuntimeError(f"No downloadable entry found in {url}")
        prepared = Path(ydl.prepare_filename(info))
        mp4_path = prepared.with_suffix(".mp4")
        final_path = mp4_path if mp4_path.exists() else prepared
    return info, final_path


def download_video_url(
    config: Config,
    url: str,
    *,
    platform: str | None = None,
    channel: ChannelSource | None = None,
    output_dir: Path | None = None,
) -> DownloadedVideo:
    """Download a single YouTube or Instagram video as MP4 and return metadata + path."""
    resolved_platform = platform or infer_platform(url)
    target_dir = output_dir or config.output_dir
    target_dir.mkdir(parents=True, exist_ok=True)

    opts = _ydl_base_opts(config, resolved_platform)
    opts.update(
        {
            "noplaylist": True,
            "format": (
                "bestvideo[vcodec^=avc1][ext=mp4]+bestaudio[ext=m4a]/"
                "bestvideo[ext=mp4]+bestaudio[ext=m4a]/"
                "best[ext=mp4]/best"
            ),
            "merge_output_format": "mp4",
            "outtmpl": str(target_dir / f"{resolved_platform}_%(id)s.%(ext)s"),
            "ignoreerrors": False,
        }
    )

    try:
        info, final_path = _extract_ydl_video(opts, url)
    except Exception as primary_exc:
        if resolved_platform != "youtube" or not _should_retry_youtube_download(primary_exc):
            raise

        fallback_attempts: list[dict] = []
        for clients in (["android_vr"], ["android_sdkless"]):
            attempt = dict(opts)
            attempt.pop("cookiefile", None)
            attempt.pop("cookiesfrombrowser", None)
            attempt["extractor_args"] = {"youtube": {"player_client": clients}}
            fallback_attempts.append(attempt)
        if "cookiefile" in opts or "cookiesfrombrowser" in opts:
            no_cookie_attempt = dict(opts)
            no_cookie_attempt.pop("cookiefile", None)
            no_cookie_attempt.pop("cookiesfrombrowser", None)
            fallback_attempts.append(no_cookie_attempt)

        info = None
        final_path = Path()
        for attempt_opts in fallback_attempts:
            try:
                info, final_path = _extract_ydl_video(attempt_opts, url)
                break
            except Exception:
                continue
        if info is None:
            raise primary_exc

    if not final_path.exists() or final_path.stat().st_size == 0:
        raise FileNotFoundError(f"Downloaded video file missing or empty: {final_path}")

    vid = str(info.get("id") or _sanitize_stem(url)).strip()
    uploader = str(info.get("uploader") or info.get("channel") or "").strip()
    ch_name = channel.name if channel else (uploader or resolved_platform.title())
    ch_url = channel.url if channel else str(info.get("channel_url") or info.get("uploader_url") or url)
    niche = channel.niche if channel else ""

    raw_tags = info.get("tags") or []
    tags = [str(t).strip() for t in raw_tags if isinstance(t, str) and t.strip()][:15]

    return DownloadedVideo(
        platform=resolved_platform,
        video_id=vid,
        source_url=str(info.get("webpage_url") or url).strip(),
        channel_name=ch_name,
        channel_url=ch_url,
        niche=niche,
        original_title=str(info.get("title") or "").strip(),
        original_description=str(info.get("description") or "").strip(),
        uploader=uploader or ch_name,
        duration=float(info["duration"]) if isinstance(info.get("duration"), (int, float)) else None,
        tags=tags,
        file_path=final_path,
    )


def _download_direct_mp4(candidate: CandidateVideo, output_dir: Path) -> DownloadedVideo:
    """Download a direct MP4 CDN URL returned by SocialCrawl."""
    output_dir.mkdir(parents=True, exist_ok=True)
    dest = output_dir / f"{candidate.platform}_{_sanitize_stem(candidate.video_id)}.mp4"
    req = urllib.request.Request(
        candidate.direct_media_url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Referer": "https://www.instagram.com/",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp, dest.open("wb") as handle:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            handle.write(chunk)
    if not dest.exists() or dest.stat().st_size == 0:
        raise FileNotFoundError(f"Direct MP4 download produced empty file: {dest}")

    hashtags = re.findall(r"#([A-Za-z0-9_]+)", candidate.description or "")
    tags = list(dict.fromkeys(hashtags))[:15]
    return DownloadedVideo(
        platform=candidate.platform,
        video_id=candidate.video_id,
        source_url=candidate.url,
        channel_name=candidate.channel.name,
        channel_url=candidate.channel.url,
        niche=candidate.channel.niche,
        original_title=candidate.title,
        original_description=candidate.description,
        uploader=candidate.uploader,
        duration=candidate.duration,
        tags=tags,
        file_path=dest,
    )


_PART_PATTERNS = [
    re.compile(r"(?i)(?:#|\b)(?:part|pt|episode|ep)\.?\s*[-:]?\s*(\d{1,2})\b"),
    re.compile(r"(?i)\bp\s*[-:]?\s*(\d{1,2})\b(?=\s*(?:$|[|:\-\)\]]))"),
    re.compile(r"[\(\[]\s*(\d{1,2})\s*/\s*\d{1,2}\s*[\)\]]"),
    re.compile(r"(?:పార్ట్|భాగం)\s*[-:]?\s*(\d{1,2})"),
]


def extract_part_info(title: str) -> tuple[str, int | None]:
    """Return (normalized_base_title, part_number) for detecting multi-part video series."""
    raw = (title or "").strip()
    if not raw:
        return "", None

    part_num: int | None = None
    cleaned = raw
    for pat in _PART_PATTERNS:
        match = pat.search(cleaned)
        if match:
            if part_num is None:
                part_num = int(match.group(1))
            cleaned = pat.sub(" ", cleaned)

    # Strip hashtags, common separator punctuation, and emojis/symbols for clean base matching.
    cleaned = re.sub(r"#\S+", " ", cleaned)
    cleaned = re.sub(r"[|:\-–—_\[\]\(\)\"'!?.,/]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    return cleaned, part_num


def group_video_parts(
    candidates: list[CandidateVideo],
    picked: CandidateVideo,
    posted_keys: set[str],
) -> list[CandidateVideo]:
    """Find all unposted parts of a multi-part series matching picked, sorted Part 1..N."""
    picked_base, picked_part = extract_part_info(picked.title)
    if len(re.sub(r"\s+", "", picked_base)) < 4:
        return [picked]

    matched: list[tuple[int, int, CandidateVideo]] = []
    has_explicit_part = picked_part is not None
    for idx, cand in enumerate(candidates):
        cand_base, cand_part = extract_part_info(cand.title)
        if cand_base != picked_base:
            continue
        if cand_part is not None:
            has_explicit_part = True
        sort_num = cand_part if cand_part is not None else 1
        matched.append((sort_num, idx, cand))

    if not has_explicit_part or len(matched) <= 1:
        return [picked]

    # Deduplicate by video_id, sort by part number ascending, and skip already-posted parts.
    seen_ids: set[str] = set()
    ordered: list[CandidateVideo] = []
    for _, _, cand in sorted(matched, key=lambda row: (row[0], row[1])):
        if cand.video_id in seen_ids:
            continue
        seen_ids.add(cand.video_id)
        if f"{cand.platform}:{cand.video_id}" not in posted_keys:
            ordered.append(cand)

    return ordered or [picked]


def _probe_stream_info(video_path: Path) -> tuple[int, int, bool]:
    """Return (width, height, has_audio) via ffprobe."""
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_streams",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    width, height, has_audio = 1080, 1920, False
    if proc.returncode != 0:
        return width, height, has_audio
    try:
        info = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return width, height, has_audio
    for stream in info.get("streams") or []:
        if stream.get("codec_type") == "video":
            w = int(stream.get("width") or 1080)
            h = int(stream.get("height") or 1920)
            width = w - (w % 2)
            height = h - (h % 2)
        elif stream.get("codec_type") == "audio":
            has_audio = True
    return max(2, width), max(2, height), has_audio


def merge_video_files(video_paths: list[Path], destination: Path) -> Path:
    """Concatenate multiple part MP4s in order into one normalized full MP4."""
    if not video_paths:
        raise ValueError("video_paths cannot be empty")
    if len(video_paths) == 1:
        return video_paths[0]

    target_w, target_h, _ = _probe_stream_info(video_paths[0])
    destination.parent.mkdir(parents=True, exist_ok=True)

    cmd = ["ffmpeg", "-y"]
    filter_parts: list[str] = []
    concat_inputs: list[str] = []

    for idx, path in enumerate(video_paths):
        cmd.extend(["-i", str(path)])
        _, _, has_audio = _probe_stream_info(path)
        filter_parts.append(
            f"[{idx}:v]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
            f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p[v{idx}]"
        )
        if has_audio:
            filter_parts.append(
                f"[{idx}:a]aresample=48000:async=1,aformat=channel_layouts=stereo[a{idx}]"
            )
        else:
            filter_parts.append(f"anullsrc=channel_layout=stereo:sample_rate=48000:d=0.1[a{idx}]")
        concat_inputs.append(f"[v{idx}][a{idx}]")

    n = len(video_paths)
    filter_parts.append(f"{''.join(concat_inputs)}concat=n={n}:v=1:a=1[vout][aout]")
    cmd.extend(
        [
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(destination),
        ]
    )
    subprocess.run(cmd, capture_output=True, text=True, check=True)
    if not destination.exists() or destination.stat().st_size == 0:
        raise FileNotFoundError(f"Merged video file missing or empty: {destination}")
    return destination


def choose_platform_order(
    available_platforms: list[str],
    platform_weights: dict[str, int] | None,
    platform_counts: dict[str, int] | None,
    rng: random.Random,
) -> list[str]:
    """Order platforms using cycle-quota weighted priority (e.g. 14 youtube : 6 instagram)."""
    unique = list(dict.fromkeys(available_platforms))
    if len(unique) <= 1:
        return unique

    weights_cfg = platform_weights or {}
    counts_cfg = platform_counts or {}
    raw_weights = [max(1, int(weights_cfg.get(p, 1))) for p in unique]
    remaining = [max(0, w - int(counts_cfg.get(p, 0))) for p, w in zip(unique, raw_weights)]

    pick_weights = remaining if sum(remaining) > 0 else raw_weights
    primary = rng.choices(unique, weights=pick_weights, k=1)[0]
    rest = [p for p in unique if p != primary]
    rng.shuffle(rest)
    return [primary] + rest


def download_candidate(
    config: Config, candidate: CandidateVideo, *, output_dir: Path | None = None
) -> DownloadedVideo:
    """Download a selected CandidateVideo, preferring direct CDN MP4 if available."""
    target_dir = output_dir or config.output_dir
    if candidate.direct_media_url:
        try:
            return _download_direct_mp4(candidate, target_dir)
        except Exception as exc:
            print(f"Direct CDN download failed ({exc}); falling back to yt-dlp...")
    return download_video_url(
        config,
        candidate.url,
        platform=candidate.platform,
        channel=candidate.channel,
        output_dir=target_dir,
    )


def _download_series(
    config: Config,
    parts: list[CandidateVideo],
    *,
    combine_parts: bool = False,
    socialcrawl_yt_attempted: bool = False,
) -> tuple[list[DownloadedVideo], bool]:
    """Download one video or all parts of a multi-part story in order."""
    downloaded: list[DownloadedVideo] = []
    for part in parts:
        try:
            dl = download_candidate(config, part)
        except Exception as exc:
            msg = str(exc)
            if (
                part.platform == "youtube"
                and "confirm you" in msg.lower()
                and "bot" in msg.lower()
                and config.socialcrawl_api_key
                and not socialcrawl_yt_attempted
                and os.environ.get("SOCIALCRAWL_YOUTUBE_FALLBACK", "").strip().lower()
                in {"1", "yes", "true", "on"}
            ):
                socialcrawl_yt_attempted = True
                print("YouTube bot check triggered; trying SocialCrawl once...")
                dl = _download_youtube_socialcrawl(
                    config, part.url, channel=part.channel, candidate=part
                )
            else:
                raise
        dl.part_keys = [dl.history_key]
        dl.part_urls = [dl.source_url]
        downloaded.append(dl)

    if len(downloaded) == 1:
        return downloaded, socialcrawl_yt_attempted

    if not combine_parts:
        return downloaded, socialcrawl_yt_attempted

    first = downloaded[0]
    base_title, _ = extract_part_info(first.original_title)
    pretty_base = first.original_title
    for pat in _PART_PATTERNS:
        pretty_base = pat.sub(" ", pretty_base)
    pretty_base = re.sub(r"\s+", " ", pretty_base).strip(" -:|") or base_title or first.channel_name

    merged_path = config.output_dir / f"{first.platform}_{_sanitize_stem(first.video_id)}_full.mp4"
    merge_video_files([d.file_path for d in downloaded], merged_path)

    total_duration = (
        sum(d.duration for d in downloaded if d.duration is not None)
        if all(d.duration is not None for d in downloaded)
        else None
    )
    all_tags: list[str] = []
    for d in downloaded:
        for tag in d.tags:
            if tag not in all_tags:
                all_tags.append(tag)
    combined_desc = "\n\n".join(
        f"Part {idx + 1}: {d.original_description or d.original_title}"
        for idx, d in enumerate(downloaded)
    )

    merged = DownloadedVideo(
        platform=first.platform,
        video_id=first.video_id,
        source_url=first.source_url,
        channel_name=first.channel_name,
        channel_url=first.channel_url,
        niche=first.niche,
        original_title=f"{pretty_base} (Full Story - {len(downloaded)} Parts)",
        original_description=combined_desc,
        uploader=first.uploader,
        duration=total_duration,
        tags=all_tags[:15],
        file_path=merged_path,
        part_keys=[d.history_key for d in downloaded],
        part_urls=[d.source_url for d in downloaded],
    )
    return [merged], socialcrawl_yt_attempted


def pick_and_download(
    config: Config,
    posted_keys: set[str],
    *,
    platform_filter: str | None = None,
    platform_counts: dict[str, int] | None = None,
    rng: random.Random | None = None,
) -> list[DownloadedVideo]:
    """Weighted-random pick of channel + random unposted video (combining multi-part stories)."""
    selection, channels = load_channels(config, platform_filter=platform_filter)
    if not channels:
        raise RuntimeError(
            f"No enabled channels found in {config.channels_path}. "
            "Add your public YouTube/Instagram channels and set enabled: true."
        )

    pool_size = max(1, int(selection.get("recent_pool_size", 30)))
    max_duration = max(0, int(selection.get("max_duration_seconds", 0)))
    retry_others = bool(selection.get("retry_other_channels_on_failure", False))
    retry_other_platforms = bool(selection.get("retry_other_platforms", False))
    combine_parts = bool(selection.get("combine_parts", False))
    platform_weights = selection.get("platform_weights") or {"youtube": 14, "instagram": 6}

    rand = rng or random.Random()
    by_platform: dict[str, list[ChannelSource]] = {}
    for ch in channels:
        by_platform.setdefault(ch.platform, []).append(ch)
    for plat_channels in by_platform.values():
        rand.shuffle(plat_channels)

    plat_order = choose_platform_order(
        list(by_platform.keys()), platform_weights, platform_counts, rand
    )
    if retry_other_platforms:
        order: list[ChannelSource] = []
        for plat in plat_order:
            order.extend(by_platform[plat])
    else:
        order = list(by_platform[plat_order[0]])
    if not retry_others:
        order = order[:1]

    errors: list[str] = []
    youtube_bot_blocked = False
    socialcrawl_yt_attempted = False
    with WireGuardRotator(config.wg_configs) as vpn:
        for channel in order:
            if channel.platform == "youtube" and youtube_bot_blocked:
                continue
            if channel.platform == "youtube" and vpn.has_configs and not vpn.is_connected:
                if not vpn.ensure_connected():
                    errors.append("WireGuard VPN: no working profile available")
            print(f"Checking channel: {channel.name} ({channel.platform}) -> {channel.url}")
            try:
                candidates = fetch_channel_candidates(
                    config, channel, pool_size=pool_size, max_duration=max_duration
                )
            except Exception as exc:
                if channel.platform == "youtube" and _is_youtube_bot_error(exc) and vpn.rotate():
                    try:
                        candidates = fetch_channel_candidates(
                            config, channel, pool_size=pool_size, max_duration=max_duration
                        )
                    except Exception as retry_exc:
                        errors.append(f"{channel.name}: {retry_exc}")
                        continue
                else:
                    errors.append(f"{channel.name}: {exc}")
                    continue

            unposted = [c for c in candidates if f"{c.platform}:{c.video_id}" not in posted_keys]
            if not unposted:
                errors.append(f"{channel.name}: no unposted videos found in top {pool_size}")
                continue

            rand.shuffle(unposted)
            for pick in unposted[:2]:
                parts = group_video_parts(candidates, pick, posted_keys)
                if len(parts) > 1:
                    print(
                        f"Detected {len(parts)}-part series for '{pick.title}': "
                        + ", ".join(p.video_id for p in parts)
                    )
                else:
                    print(f"Picked video: {pick.title or pick.video_id} ({pick.url})")
                while True:
                    try:
                        videos, socialcrawl_yt_attempted = _download_series(
                            config,
                            parts,
                            combine_parts=combine_parts,
                            socialcrawl_yt_attempted=socialcrawl_yt_attempted,
                        )
                        return videos
                    except Exception as exc:
                        msg = str(exc)
                        errors.append(f"{channel.name} ({pick.video_id}): {msg}")
                        if channel.platform == "youtube" and _is_youtube_bot_error(exc):
                            if vpn.has_configs and vpn.rotate():
                                print("YouTube blocked current VPN IP; retrying download on next WireGuard profile...")
                                continue
                            youtube_bot_blocked = True
                            print("YouTube blocked on this IP; skipping remaining YouTube channels.")
                            break
                        break
                if youtube_bot_blocked:
                    break

    if youtube_bot_blocked:
        if config.yt_cookies_file and config.yt_cookies_file.exists():
            raise RuntimeError(
                "YouTube blocked downloads on this server IP ('Sign in to confirm you're not a bot'), "
                "which usually means the YT_COOKIES_TXT secret has expired or been rotated by YouTube. "
                "Re-export fresh cookies from an Incognito Chrome window to YT_COOKIES_TXT (or run with platform=any so Instagram can run, or set YT_PROXY). "
                f"Details: {'; '.join(errors)}"
            )
        raise RuntimeError(
            "YouTube blocked downloads from this server IP ('Sign in to confirm you're not a bot'). "
            "Add YT_COOKIES_TXT to GitHub Secrets (or run locally on your Mac / use platform=any so Instagram channels can run). "
            f"Details: {'; '.join(errors)}"
        )

    detail = "; ".join(errors) if errors else "unknown error"
    raise RuntimeError(f"Could not download any unposted video from configured channels: {detail}")
