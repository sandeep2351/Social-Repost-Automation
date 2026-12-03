"""Track already-reposted videos so daily runs never duplicate content."""

from datetime import datetime, timezone
import json
from pathlib import Path


def load_history(path: Path) -> dict:
    if not path.exists():
        return {"posted": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"posted": []}
    if not isinstance(data, dict) or not isinstance(data.get("posted"), list):
        return {"posted": []}
    return data


def posted_keys(path: Path) -> set[str]:
    data = load_history(path)
    return {
        str(item.get("key")).strip()
        for item in data["posted"]
        if isinstance(item, dict) and item.get("key")
    }


def record_post(
    path: Path,
    *,
    key: str,
    platform: str,
    channel_name: str,
    source_url: str,
    title: str,
    drive_video_id: str | None,
    drive_thumb_id: str | None,
    youtube_video_id: str | None,
) -> None:
    data = load_history(path)
    data["posted"].append(
        {
            "key": key,
            "platform": platform,
            "channel_name": channel_name,
            "source_url": source_url,
            "title": title,
            "drive_video_id": drive_video_id,
            "drive_thumb_id": drive_thumb_id,
            "youtube_video_id": youtube_video_id,
            "posted_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
