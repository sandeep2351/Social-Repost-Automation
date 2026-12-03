"""Upload downloaded videos and thumbnails to Google Drive and YouTube."""

from pathlib import Path

from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from .config import Config
from .google_auth import service
from .metadata import VideoMetadata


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
