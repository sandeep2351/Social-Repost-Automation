"""Unit tests for config, source normalization, metadata fallback, history, and thumbnail rendering."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from curator.config import Config
from curator.history import posted_keys, record_post
from curator.metadata import generate_metadata
from curator.sources import (
    ChannelSource,
    DownloadedVideo,
    infer_platform,
    load_channels,
    normalize_channel_url,
    parse_socialcrawl_instagram_items,
    select_socialcrawl_youtube_streams,
)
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

    def test_parse_socialcrawl_instagram_items(self) -> None:
        ch = ChannelSource(
            name="toonmagicai_13",
            platform="instagram",
            url="https://www.instagram.com/toonmagicai_13",
            niche="stories",
        )
        payload = {
            "success": True,
            "data": {
                "items": [
                    {
                        "post": {
                            "id": "4044028927108295653",
                            "url": "https://www.instagram.com/reel/DgfRuINsavl/",
                            "content": {
                                "text": "Cozy Wooden Music Box\n#ghiblistyle #stories",
                                "media_urls": "https://cdn.example.com/video.mp4",
                            },
                        }
                    },
                    {
                        "post": {
                            "id": "999",
                            "url": "https://www.instagram.com/p/ImageOnly123/",
                            "content": {
                                "text": "Static image post",
                                "media_urls": "https://cdn.example.com/photo.jpg",
                            },
                        }
                    },
                ]
            },
        }
        items = parse_socialcrawl_instagram_items(payload, ch)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].video_id, "DgfRuINsavl")
        self.assertEqual(items[0].direct_media_url, "https://cdn.example.com/video.mp4")
        self.assertEqual(items[0].title, "Cozy Wooden Music Box")

    def test_select_socialcrawl_youtube_streams(self) -> None:
        videos = [
            {"itag": 18, "mimeType": 'video/mp4; codecs="avc1.42001E, mp4a.40.2"', "height": 360, "bitrate": 500000, "url": "https://v/18"},
            {"itag": 137, "mimeType": 'video/mp4; codecs="avc1.640028"', "height": 1080, "bitrate": 3400000, "url": "https://v/137"},
            {"itag": 399, "mimeType": 'video/mp4; codecs="av01.0.08M.08"', "height": 1080, "bitrate": 2100000, "url": "https://v/399"},
        ]
        audios = [
            {"itag": 251, "mimeType": 'audio/webm; codecs="opus"', "bitrate": 160000, "url": "https://a/251"},
            {"itag": 140, "mimeType": 'audio/mp4; codecs="mp4a.40.2"', "bitrate": 128000, "url": "https://a/140"},
        ]
        v_url, a_url, muxed_url = select_socialcrawl_youtube_streams(videos, audios)
        self.assertEqual(v_url, "https://v/137")
        self.assertEqual(a_url, "https://a/140")
        self.assertEqual(muxed_url, "https://v/18")


if __name__ == "__main__":
    unittest.main()
