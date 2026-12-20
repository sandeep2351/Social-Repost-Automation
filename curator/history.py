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
    keys: set[str] = set()
    for item in data["posted"]:
        if not isinstance(item, dict):
            continue
        if item.get("key"):
            keys.add(str(item["key"]).strip())
        for part_key in item.get("part_keys") or []:
            if part_key:
                keys.add(str(part_key).strip())
    return keys


def recent_platform_counts(path: Path, cycle_size: int = 20) -> dict[str, int]:
    """Count youtube/instagram uploads in the current cycle_size window."""
    data = load_history(path)
    posted = [item for item in data["posted"] if isinstance(item, dict)]
    if not posted or cycle_size <= 0:
        return {"youtube": 0, "instagram": 0}
    remainder = len(posted) % cycle_size
    if remainder == 0:
        return {"youtube": 0, "instagram": 0}
    window = posted[-remainder:]
    counts = {"youtube": 0, "instagram": 0}
    for item in window:
        plat = str(item.get("platform") or "").strip().lower()
        if plat in counts:
            counts[plat] += 1
    return counts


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
    instagram_media_id: str | None = None,
    part_keys: list[str] | None = None,
) -> None:
    data = load_history(path)
    entry: dict = {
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
    if instagram_media_id:
        entry["instagram_media_id"] = instagram_media_id
    if part_keys and len(part_keys) > 1:
        entry["part_keys"] = part_keys
    data["posted"].append(entry)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def instagram_synced_youtube_ids(
    posted_history_path: Path,
    backfill_history_path: Path | None = None,
) -> set[str]:
    """Return YouTube video IDs that have already been published to Instagram."""
    synced: set[str] = set()
    for item in load_history(posted_history_path)["posted"]:
        if isinstance(item, dict) and item.get("youtube_video_id") and item.get("instagram_media_id"):
            synced.add(str(item["youtube_video_id"]).strip())
    if backfill_history_path is not None:
        for item in load_history(backfill_history_path)["posted"]:
            if isinstance(item, dict) and item.get("youtube_video_id") and item.get("instagram_media_id"):
                synced.add(str(item["youtube_video_id"]).strip())
    return synced


def mark_youtube_instagram_synced(
    posted_history_path: Path,
    backfill_history_path: Path,
    *,
    youtube_video_id: str,
    instagram_media_id: str,
    title: str,
    youtube_url: str,
    permalink: str | None = None,
) -> None:
    """Record a YouTube -> Instagram sync in backfill history and update posted_history if present."""
    posted_data = load_history(posted_history_path)
    updated_posted = False
    for item in posted_data["posted"]:
        if isinstance(item, dict) and item.get("youtube_video_id") == youtube_video_id:
            item["instagram_media_id"] = instagram_media_id
            if permalink:
                item["instagram_permalink"] = permalink
            updated_posted = True
    if updated_posted:
        posted_history_path.parent.mkdir(parents=True, exist_ok=True)
        posted_history_path.write_text(json.dumps(posted_data, indent=2) + "\n", encoding="utf-8")

    backfill_data = load_history(backfill_history_path)
    backfill_data["posted"].append(
        {
            "youtube_video_id": youtube_video_id,
            "youtube_url": youtube_url,
            "title": title,
            "instagram_media_id": instagram_media_id,
            "instagram_permalink": permalink,
            "posted_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    backfill_history_path.parent.mkdir(parents=True, exist_ok=True)
    backfill_history_path.write_text(json.dumps(backfill_data, indent=2) + "\n", encoding="utf-8")
