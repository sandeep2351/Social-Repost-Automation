"""Discover and download public YouTube and Instagram videos."""

from dataclasses import dataclass, field
import http.cookiejar
import json
from pathlib import Path
import random
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlparse, urlunparse

import yt_dlp

from .config import Config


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
        cleaned = urlunparse((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", query, ""))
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
    cookie_file = config.ig_cookies_file if platform == "instagram" else config.yt_cookies_file
    if cookie_file and cookie_file.exists():
        opts["cookiefile"] = str(cookie_file)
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


def _stream_to_file(url: str, dest: Path, *, referer: str = "") -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        )
    }
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=90) as resp, dest.open("wb") as handle:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            handle.write(chunk)
    if not dest.exists() or dest.stat().st_size == 0:
        raise FileNotFoundError(f"Downloaded stream file is missing or empty: {dest}")
    return dest


def select_socialcrawl_youtube_streams(
    video_items: list[dict], audio_items: list[dict]
) -> tuple[str, str, str]:
    """Return (video_url, audio_url, muxed_url) from SocialCrawl youtube/video/files + audio."""
    muxed_url = ""
    best_video_url = ""
    best_video_score = -1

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
            # Prefer H.264 (avc1) up to 1080p for universal YouTube/ffmpeg compatibility.
            codec_bonus = 2000 if "avc1" in mime else 0
            capped_h = min(height, 1920)
            score = codec_bonus + capped_h * 10 + min(bitrate // 100000, 9)
            if score > best_video_score:
                best_video_score = score
                best_video_url = str(item["url"])

    best_audio_url = ""
    best_audio_score = -1
    for item in audio_items:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        mime = str(item.get("mimeType") or "").lower()
        bitrate = int(item.get("bitrate") or 0)
        mp4_bonus = 1000000 if "audio/mp4" in mime else 0
        score = mp4_bonus + bitrate
        if score > best_audio_score:
            best_audio_score = score
            best_audio_url = str(item["url"])

    return best_video_url, best_audio_url, muxed_url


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
    """Fallback YouTube downloader via SocialCrawl when yt-dlp hits datacenter bot checks."""
    target_dir = output_dir or config.output_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    vid = candidate.video_id if candidate else _extract_youtube_id(url)
    canonical_url = f"https://www.youtube.com/watch?v={vid}"
    encoded = urllib.parse.quote(canonical_url, safe="")

    files_resp = _socialcrawl_get(config, f"/v1/youtube/video/files?url={encoded}")
    audio_resp = _socialcrawl_get(config, f"/v1/youtube/video/audio?url={encoded}")
    video_items = (files_resp.get("data") or {}).get("items") or []
    audio_items = (audio_resp.get("data") or {}).get("items") or []

    v_url, a_url, muxed_url = select_socialcrawl_youtube_streams(video_items, audio_items)
    final_path = target_dir / f"youtube_{_sanitize_stem(vid)}.mp4"

    downloaded = False
    if v_url and a_url:
        tmp_v = target_dir / f"youtube_{_sanitize_stem(vid)}.video.tmp"
        tmp_a = target_dir / f"youtube_{_sanitize_stem(vid)}.audio.tmp"
        try:
            _stream_to_file(v_url, tmp_v)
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
        finally:
            tmp_v.unlink(missing_ok=True)
            tmp_a.unlink(missing_ok=True)

    if not downloaded and muxed_url:
        _stream_to_file(muxed_url, final_path)
        downloaded = final_path.exists() and final_path.stat().st_size > 0

    if not downloaded:
        raise RuntimeError(f"SocialCrawl returned no downloadable streams for {canonical_url}")

    # Fetch rich YouTube metadata (title/description/tags) when available.
    title = candidate.title if candidate else ""
    description = candidate.description if candidate else ""
    uploader = candidate.uploader if candidate else ""
    duration = candidate.duration if candidate else None
    tags: list[str] = []
    try:
        meta_resp = _socialcrawl_get(config, f"/v1/youtube/video?url={encoded}")
        post = (meta_resp.get("data") or {}).get("post") or {}
        content = post.get("content") or {}
        author = post.get("author") or {}
        ext = post.get("ext") or {}
        text = str(content.get("text") or "").strip()
        if text:
            title = title or text.splitlines()[0].strip()[:100]
            description = description or text
        uploader = uploader or str(author.get("display_name") or author.get("username") or "").strip()
        if duration is None and isinstance(content.get("duration_seconds"), (int, float)):
            duration = float(content["duration_seconds"])
        raw_tags = (ext.get("tags") or []) + (ext.get("hashtags") or [])
        tags = [str(t).strip() for t in raw_tags if isinstance(t, str) and t.strip()][:15]
    except Exception:
        pass

    ch_name = channel.name if channel else (uploader or "YouTube")
    ch_url = channel.url if channel else canonical_url
    niche = channel.niche if channel else ""

    return DownloadedVideo(
        platform="youtube",
        video_id=vid,
        source_url=canonical_url,
        channel_name=ch_name,
        channel_url=ch_url,
        niche=niche,
        original_title=title,
        original_description=description,
        uploader=uploader or ch_name,
        duration=duration,
        tags=tags,
        file_path=final_path,
    )


def download_video_url(
    config: Config,
    url: str,
    *,
    platform: str | None = None,
    channel: ChannelSource | None = None,
    candidate: CandidateVideo | None = None,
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
    except Exception as exc:
        if resolved_platform == "youtube" and config.socialcrawl_api_key:
            print(f"yt-dlp download failed ({exc}); retrying via SocialCrawl...")
            return _download_youtube_socialcrawl(
                config,
                url,
                channel=channel,
                candidate=candidate,
                output_dir=target_dir,
            )
        raise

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
        candidate=candidate,
        output_dir=target_dir,
    )


def pick_and_download(
    config: Config,
    posted_keys: set[str],
    *,
    platform_filter: str | None = None,
    rng: random.Random | None = None,
) -> DownloadedVideo:
    """Randomly pick a channel, pick a random recent unposted video, and download it."""
    selection, channels = load_channels(config, platform_filter=platform_filter)
    if not channels:
        raise RuntimeError(
            f"No enabled channels found in {config.channels_path}. "
            "Add your public YouTube/Instagram channels and set enabled: true."
        )

    pool_size = max(1, int(selection.get("recent_pool_size", 15)))
    max_duration = max(0, int(selection.get("max_duration_seconds", 0)))
    retry_others = bool(selection.get("retry_other_channels_on_failure", True))

    rand = rng or random.Random()
    order = list(channels)
    rand.shuffle(order)
    if not retry_others:
        order = order[:1]

    errors: list[str] = []
    for channel in order:
        print(f"Checking channel: {channel.name} ({channel.platform}) -> {channel.url}")
        try:
            candidates = fetch_channel_candidates(
                config, channel, pool_size=pool_size, max_duration=max_duration
            )
        except Exception as exc:
            errors.append(f"{channel.name}: {exc}")
            continue

        unposted = [c for c in candidates if f"{c.platform}:{c.video_id}" not in posted_keys]
        if not unposted:
            errors.append(f"{channel.name}: no unposted videos found in top {pool_size}")
            continue

        rand.shuffle(unposted)
        for pick in unposted:
            print(f"Picked video: {pick.title or pick.video_id} ({pick.url})")
            try:
                return download_candidate(config, pick)
            except Exception as exc:
                errors.append(f"{channel.name} ({pick.video_id}): {exc}")
                continue

    detail = "; ".join(errors) if errors else "unknown error"
    raise RuntimeError(f"Could not download any unposted video from configured channels: {detail}")
