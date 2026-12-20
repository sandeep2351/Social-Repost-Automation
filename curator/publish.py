"""Upload downloaded videos and thumbnails to Google Drive, YouTube, and Instagram Reels."""

import json
import os
from pathlib import Path
import re
import subprocess
import time

from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload
import requests

from .config import Config
from .google_auth import service
from .metadata import VideoMetadata

IG_CAPTION_MAX_LEN = 2200


def _drive(config: Config):
    return service(config, "drive", "v3")


def ensure_folder(config: Config) -> str:
    """Return configured Drive folder ID, or create/reuse config.drive_folder_name."""
    if config.drive_folder_id:
        return config.drive_folder_id
    if config.drive_folder_state_path.exists():
        saved = config.drive_folder_state_path.read_text(encoding="utf-8").strip()
        if saved:
            return saved

    drive = _drive(config)
    created = (
        drive.files()
        .create(
            body={
                "name": config.drive_folder_name,
                "mimeType": "application/vnd.google-apps.folder",
            },
            fields="id",
        )
        .execute()
    )
    folder_id = created["id"]
    config.state_dir.mkdir(parents=True, exist_ok=True)
    config.drive_folder_state_path.write_text(folder_id, encoding="utf-8")
    return folder_id


def upload_drive(
    config: Config, path: Path, folder_id: str, *, remote_name: str | None = None
) -> str:
    """Upload a file into the target Google Drive folder and return its file ID."""
    drive = _drive(config)
    media = MediaFileUpload(str(path), resumable=True)
    created = (
        drive.files()
        .create(
            body={"name": remote_name or path.name, "parents": [folder_id]},
            media_body=media,
            fields="id, webViewLink",
        )
        .execute()
    )
    return created["id"]


def upload_youtube(
    config: Config,
    video_path: Path,
    thumb_path: Path,
    metadata: VideoMetadata,
) -> str:
    """Upload the video to YouTube and attach the custom thumbnail."""
    youtube = service(config, "youtube", "v3")
    body = {
        "snippet": {
            "title": metadata.title[:100],
            "description": metadata.description,
            "tags": metadata.tags,
            "categoryId": config.youtube_category_id,
            "defaultLanguage": "en",
        },
        "status": {
            "privacyStatus": config.youtube_privacy,
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    while response is None:
        _, response = request.next_chunk()
    video_id = response["id"]

    if thumb_path.exists():
        try:
            youtube.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(str(thumb_path), mimetype="image/jpeg"),
            ).execute()
        except HttpError as error:
            print(f"Video {video_id} uploaded, but thumbnail upload failed: {error}")
    else:
        print(f"Video {video_id} uploaded (no thumbnail file found at {thumb_path}).")

    return video_id


def make_drive_public_url(config: Config, file_id: str) -> str:
    """Grant public read access to a Drive file and return its direct download URL."""
    drive = _drive(config)
    drive.permissions().create(
        fileId=file_id,
        body={"type": "anyone", "role": "reader"},
        fields="id",
    ).execute()
    return f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"


def delete_drive_file(config: Config, file_id: str) -> None:
    """Delete a temporary file from Google Drive (best-effort)."""
    drive = _drive(config)
    drive.files().delete(fileId=file_id).execute()


def youtube_thumbnail_url(video_id: str) -> str | None:
    """Return the highest-resolution publicly reachable YouTube thumbnail JPEG URL."""
    if not video_id:
        return None
    for variant in ("maxresdefault.jpg", "sddefault.jpg", "hqdefault.jpg"):
        url = f"https://i.ytimg.com/vi/{video_id}/{variant}"
        try:
            resp = requests.head(url, timeout=10, allow_redirects=True)
            if resp.status_code == 200:
                return url
        except requests.RequestException:
            continue
    return None


def _format_hashtags(tags: list[str], existing_text: str, *, limit: int = 15) -> str:
    existing_lower = {m.lower() for m in re.findall(r"#([A-Za-z0-9_]+)", existing_text)}
    hashtags: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        cleaned = re.sub(r"[^A-Za-z0-9_]+", "", str(raw).strip().lstrip("#"))
        if not cleaned or len(cleaned) < 2:
            continue
        low = cleaned.lower()
        if low in existing_lower or low in seen:
            continue
        seen.add(low)
        hashtags.append(f"#{cleaned}")
        if len(hashtags) >= limit:
            break
    return " ".join(hashtags)


def _strip_source_credit(text: str) -> str:
    """Remove any embedded '--- Source Credit ---' block from descriptions."""
    cleaned = re.split(r"\n*\s*---\s*Source Credit\s*---.*", text or "", maxsplit=1, flags=re.IGNORECASE | re.DOTALL)[0]
    lines = [
        line
        for line in cleaned.splitlines()
        if not re.match(r"^\s*(Creator\s*/\s*Channel|Channel URL|Original Video(?:\s*\(Part\s*\d+\))?)\s*:", line, re.IGNORECASE)
    ]
    return "\n".join(lines).strip()


def build_instagram_caption(
    *,
    title: str,
    description: str,
    tags: list[str],
    youtube_video_id: str | None = None,
    youtube_channel_url: str = "",
) -> str:
    """Build an Instagram Reels caption with description, hashtags, and YouTube links."""
    clean_title = (title or "").strip()
    clean_desc = _strip_source_credit(description)
    if clean_title and clean_title.lower() not in clean_desc.lower()[: max(120, len(clean_title) + 20)]:
        body = f"{clean_title}\n\n{clean_desc}" if clean_desc else clean_title
    else:
        body = clean_desc or clean_title

    footer_lines: list[str] = []
    if youtube_video_id:
        footer_lines.append(f"Watch on YouTube: https://www.youtube.com/watch?v={youtube_video_id}")
    if youtube_channel_url:
        footer_lines.append(f"YouTube Channel: {youtube_channel_url}")

    hashtag_line = _format_hashtags(tags, body)
    if hashtag_line:
        footer_lines.append(hashtag_line)

    footer = "\n".join(footer_lines).strip()
    if not footer:
        return body[:IG_CAPTION_MAX_LEN]
    if not body:
        return footer[:IG_CAPTION_MAX_LEN]

    combined = f"{body}\n\n{footer}"
    if len(combined) <= IG_CAPTION_MAX_LEN:
        return combined

    budget = IG_CAPTION_MAX_LEN - len(footer) - 5
    if budget <= 0:
        return footer[:IG_CAPTION_MAX_LEN]
    return f"{body[:budget].rstrip()}...\n\n{footer}"


def validate_instagram_credentials(config: Config) -> list[str]:
    """Verify the Instagram Graph API user ID and access token before downloading."""
    if not config.post_to_instagram:
        return []
    if not config.ig_user_id or not config.ig_access_token:
        return ["IG_USER_ID and IG_ACCESS_TOKEN are required when POST_TO_INSTAGRAM is enabled."]
    url = f"https://graph.facebook.com/{config.ig_graph_version}/{config.ig_user_id}"
    try:
        resp = requests.get(
            url,
            params={"fields": "id,username", "access_token": config.ig_access_token},
            timeout=15,
        )
    except requests.RequestException as exc:
        return [f"Could not reach Instagram Graph API to verify credentials: {exc}"]
    if resp.status_code != 200:
        return [
            f"Instagram Graph API credential check failed ({resp.status_code}): {resp.text}"
        ]
    return []


def _probe_codecs(video_path: Path) -> tuple[str, str]:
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
    if proc.returncode != 0:
        return ("", "")
    try:
        streams = json.loads(proc.stdout).get("streams") or []
    except json.JSONDecodeError:
        return ("", "")
    v_codec = ""
    a_codec = ""
    for stream in streams:
        ctype = stream.get("codec_type")
        cname = str(stream.get("codec_name") or "").lower()
        if ctype == "video" and not v_codec:
            v_codec = cname
        elif ctype == "audio" and not a_codec:
            a_codec = cname
    return (v_codec, a_codec)


def _ensure_reel_compatible_mp4(video_path: Path) -> tuple[Path, bool]:
    """Ensure MP4 uses H.264 video, AAC audio (if present), and faststart moov atom."""
    v_codec, a_codec = _probe_codecs(video_path)
    if (
        video_path.suffix.lower() == ".mp4"
        and v_codec == "h264"
        and a_codec in {"", "aac"}
    ):
        return (video_path, False)

    temp_path = video_path.with_name(f"{video_path.stem}.ig_reel.mp4")
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(video_path),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-ar",
        "44100",
        "-movflags",
        "+faststart",
        str(temp_path),
    ]
    subprocess.run(cmd, capture_output=True, text=True, check=True)
    return (temp_path, True)


def _create_reel_container(
    config: Config,
    caption: str,
    *,
    video_url: str | None = None,
    cover_url: str | None,
    share_to_feed: bool,
) -> tuple[str, str | None]:
    endpoint = f"https://graph.facebook.com/{config.ig_graph_version}/{config.ig_user_id}/media"
    payload = {
        "media_type": "REELS",
        "caption": caption,
        "share_to_feed": "true" if share_to_feed else "false",
        "access_token": config.ig_access_token,
    }
    if video_url:
        payload["video_url"] = video_url
    else:
        payload["upload_type"] = "resumable"
    if cover_url:
        payload["cover_url"] = cover_url
    else:
        payload["thumb_offset"] = "1000"

    resp = requests.post(endpoint, data=payload, timeout=30)
    if resp.status_code != 200:
        raise RuntimeError(f"Instagram container creation failed ({resp.status_code}): {resp.text}")
    data = resp.json()
    container_id = str(data.get("id") or "").strip()
    upload_uri = str(data.get("uri") or "").strip() or None
    if not container_id or (not video_url and not upload_uri):
        raise RuntimeError(f"Instagram container response missing id/uri: {data}")
    return container_id, upload_uri


def _upload_reel_bytes(config: Config, upload_uri: str, video_path: Path) -> None:
    file_size = video_path.stat().st_size
    headers = {
        "Authorization": f"OAuth {config.ig_access_token}",
        "offset": "0",
        "file_size": str(file_size),
        "Content-Type": "application/octet-stream",
    }
    with video_path.open("rb") as handle:
        resp = requests.post(upload_uri, headers=headers, data=handle, timeout=600)
    if resp.status_code not in {200, 201}:
        raise RuntimeError(f"Instagram binary upload failed ({resp.status_code}): {resp.text}")


def _wait_reel_ready(
    config: Config,
    container_id: str,
    *,
    poll_interval: float,
    poll_timeout: float,
) -> None:
    status_url = f"https://graph.facebook.com/{config.ig_graph_version}/{container_id}"
    deadline = time.monotonic() + poll_timeout
    while True:
        resp = requests.get(
            status_url,
            params={"fields": "status_code,status", "access_token": config.ig_access_token},
            timeout=20,
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"Instagram container status check failed ({resp.status_code}): {resp.text}"
            )
        data = resp.json()
        code = str(data.get("status_code") or "").upper()
        if code == "FINISHED":
            return
        if code in {"ERROR", "EXPIRED"}:
            raise RuntimeError(f"Instagram container processing failed: {data}")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Timed out waiting for Instagram container {container_id}: {data}")
        time.sleep(poll_interval)


def upload_instagram_reel(
    config: Config,
    video_path: Path,
    caption: str,
    *,
    video_url: str | None = None,
    cover_url: str | None = None,
    share_to_feed: bool | None = None,
    poll_interval: float = 10.0,
    poll_timeout: float = 300.0,
) -> tuple[str, str | None]:
    """Upload a video to Instagram Reels via hosted video_url or Meta's resumable flow."""
    if not config.ig_user_id or not config.ig_access_token:
        raise RuntimeError("IG_USER_ID and IG_ACCESS_TOKEN must be configured for Instagram upload.")

    feed_flag = config.ig_share_to_feed if share_to_feed is None else share_to_feed
    upload_path, cleanup_temp = (
        (video_path, False) if video_url else _ensure_reel_compatible_mp4(video_path)
    )
    try:
        container_id = ""
        last_exc: Exception | None = None
        # Try with cover_url first when available; fall back to thumb_offset if Meta rejects cover_url.
        cover_candidates = [cover_url, None] if cover_url else [None]
        for idx, active_cover in enumerate(cover_candidates):
            try:
                container_id, upload_uri = _create_reel_container(
                    config,
                    caption,
                    video_url=video_url,
                    cover_url=active_cover,
                    share_to_feed=feed_flag,
                )
                if not video_url:
                    assert upload_uri is not None
                    _upload_reel_bytes(config, upload_uri, upload_path)
                _wait_reel_ready(
                    config,
                    container_id,
                    poll_interval=poll_interval,
                    poll_timeout=poll_timeout,
                )
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                msg_low = str(exc).lower()
                is_rate_limit = "request limit reached" in msg_low or '"code":4' in msg_low
                if active_cover and idx == 0 and not is_rate_limit:
                    print(
                        f"Instagram upload with cover_url failed ({exc}); retrying with video frame thumbnail..."
                    )
                    continue
                raise
        if last_exc is not None:
            raise last_exc

        publish_url = (
            f"https://graph.facebook.com/{config.ig_graph_version}/{config.ig_user_id}/media_publish"
        )
        pub_resp = requests.post(
            publish_url,
            data={"creation_id": container_id, "access_token": config.ig_access_token},
            timeout=30,
        )
        if pub_resp.status_code != 200:
            raise RuntimeError(
                f"Instagram media_publish failed ({pub_resp.status_code}): {pub_resp.text}"
            )
        media_id = str(pub_resp.json().get("id") or "").strip()
        if not media_id:
            raise RuntimeError(f"Instagram media_publish response missing id: {pub_resp.text}")

        permalink: str | None = None
        try:
            meta_resp = requests.get(
                f"https://graph.facebook.com/{config.ig_graph_version}/{media_id}",
                params={"fields": "permalink", "access_token": config.ig_access_token},
                timeout=15,
            )
            if meta_resp.status_code == 200:
                permalink = meta_resp.json().get("permalink")
        except requests.RequestException:
            pass
        return media_id, permalink
    finally:
        if cleanup_temp:
            upload_path.unlink(missing_ok=True)
