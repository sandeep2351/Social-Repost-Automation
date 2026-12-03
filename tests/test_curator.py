"""Unit tests for config, source normalization, metadata fallback, history, and thumbnail rendering."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from curator.config import Config
from curator.history import posted_keys, record_post
from curator.metadata import generate_metadata
from curator.sources import DownloadedVideo, infer_platform, load_channels, normalize_channel_url
from curator.thumbnail import render_thumbnail


class CuratorTests(unittest.TestCase):
    def test_url_normalization_and_platform(self) -> None:
        self.assertEqual(
            normalize_channel_url("youtube", "@mkbhd"),
            "https://www.youtube.com/@mkbhd",
        )
        self.assertEqual(
            normalize_channel_url("instagram", "@nasa"),
            "https://www.instagram.com/nasa/",
        )
        self.assertEqual(
            normalize_channel_url(
                "instagram", "https://www.instagram.com/storynungs?cnvx=MWhwNDQ4a2Y0dmF6ZA=="
            ),
            "https://www.instagram.com/storynungs",
        )
        self.assertEqual(infer_platform("https://www.instagram.com/reel/abc/"), "instagram")
        self.assertEqual(infer_platform("https://youtu.be/dQw4w9WgXcQ"), "youtube")

    def test_history_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "posted_history.json"
            self.assertEqual(posted_keys(hist), set())
            record_post(
                hist,
                key="youtube:abc123",
                platform="youtube",
                channel_name="Demo",
                source_url="https://www.youtube.com/watch?v=abc123",
                title="Test Title",
                drive_video_id="d1",
                drive_thumb_id="t1",
                youtube_video_id="y1",
            )
            self.assertEqual(posted_keys(hist), {"youtube:abc123"})

    def test_fallback_metadata_includes_credit(self) -> None:
        cfg = Config()
        video = DownloadedVideo(
            platform="instagram",
            video_id="reel123",
            source_url="https://www.instagram.com/reel/reel123/",
            channel_name="Tech Creator",
            channel_url="https://www.instagram.com/techcreator/",
            niche="tech",
            original_title="Cool gadget demo",
            original_description="Testing a new gadget on desk.",
            uploader="techcreator",
            duration=24.0,
            tags=["tech", "gadgets"],
        )
        meta = generate_metadata(cfg, video, use_ai=False)
        self.assertIn("Tech Creator", meta.description)
        self.assertIn("https://www.instagram.com/reel/reel123/", meta.description)
        self.assertTrue(len(meta.title) > 0)
        self.assertTrue(len(meta.thumbnail_headline) > 0)

    def test_load_channels_filters_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config()
            cfg.channels_path = Path(tmp) / "channels.json"
            cfg.channels_path.write_text(
                json.dumps(
                    {
                        "selection": {"recent_pool_size": 10},
                        "channels": [
                            {"name": "Off", "platform": "youtube", "url": "@off", "enabled": False},
                            {"name": "On", "platform": "instagram", "url": "@on", "enabled": True},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            selection, channels = load_channels(cfg)
            self.assertEqual(selection["recent_pool_size"], 10)
            self.assertEqual(len(channels), 1)
            self.assertEqual(channels[0].name, "On")
            self.assertEqual(channels[0].url, "https://www.instagram.com/on/")

    def test_thumbnail_renders_from_synthetic_portrait_and_landscape_videos(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for label, size in (("landscape", "640x360"), ("portrait", "360x640")):
                vid = tmp_dir / f"{label}.mp4"
                thumb = tmp_dir / f"{label}.jpg"
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-f",
                        "lavfi",
                        "-i",
                        f"testsrc=duration=2:size={size}:rate=15",
                        "-pix_fmt",
                        "yuv420p",
                        str(vid),
                    ],
                    capture_output=True,
                    check=True,
                )
                out = render_thumbnail(vid, "AI BUILT THIS", f"youtube · {label}", thumb)
                self.assertTrue(out.exists())
                self.assertGreater(out.stat().st_size, 5000)


if __name__ == "__main__":
    unittest.main()
