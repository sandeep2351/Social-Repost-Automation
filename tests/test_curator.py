"""Unit tests for config, source normalization, metadata fallback, history, and thumbnail rendering."""

import json
from pathlib import Path
import random
import subprocess
import tempfile
import unittest

from curator.config import Config
from curator.history import posted_keys, recent_platform_counts, record_post
from curator.metadata import generate_metadata
from curator.sources import (
    CandidateVideo,
    ChannelSource,
    DownloadedVideo,
    choose_platform_order,
    extract_part_info,
    group_video_parts,
    infer_platform,
    load_channels,
    merge_video_files,
    normalize_channel_url,
    parse_socialcrawl_instagram_items,
)
from curator.thumbnail import probe_video, render_thumbnail


class CuratorTests(unittest.TestCase):
    def test_url_normalization_and_platform(self) -> None:
        self.assertEqual(
            normalize_channel_url("youtube", "@mkbhd"),
            "https://www.youtube.com/@mkbhd",
        )
        self.assertEqual(
            normalize_channel_url("youtube", "https://www.youtube.com/@MrNaniPML/featured"),
            "https://www.youtube.com/@MrNaniPML",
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

    def test_history_part_keys_and_platform_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "posted_history.json"
            record_post(
                hist,
                key="youtube:p1",
                platform="youtube",
                channel_name="Alex Clips 3",
                source_url="https://www.youtube.com/watch?v=p1",
                title="Story Full",
                drive_video_id=None,
                drive_thumb_id=None,
                youtube_video_id="yt1",
                part_keys=["youtube:p1", "youtube:p2"],
            )
            record_post(
                hist,
                key="instagram:ig1",
                platform="instagram",
                channel_name="storynungs",
                source_url="https://www.instagram.com/reel/ig1/",
                title="IG Story",
                drive_video_id=None,
                drive_thumb_id=None,
                youtube_video_id="yt2",
            )
            self.assertEqual(posted_keys(hist), {"youtube:p1", "youtube:p2", "instagram:ig1"})
            self.assertEqual(recent_platform_counts(hist, 20), {"youtube": 1, "instagram": 1})

    def test_weighted_platform_order_14_to_6(self) -> None:
        rng = random.Random(42)
        weights = {"youtube": 14, "instagram": 6}
        # Once 14 YouTube videos are already posted in the current 20-cycle, Instagram must be chosen first.
        order = choose_platform_order(
            ["youtube", "instagram"],
            weights,
            {"youtube": 14, "instagram": 2},
            rng,
        )
        self.assertEqual(order[0], "instagram")

        # Across 200 fresh picks, YouTube should win roughly 70% of the time.
        yt_first = sum(
            1
            for _ in range(200)
            if choose_platform_order(["youtube", "instagram"], weights, {"youtube": 0, "instagram": 0}, rng)[0]
            == "youtube"
        )
        self.assertGreater(yt_first, 115)

    def test_extract_part_info_and_grouping(self) -> None:
        ch = ChannelSource(name="Alex Clips 3", platform="youtube", url="https://www.youtube.com/@Alex_clips_3/shorts")
        c1 = CandidateVideo("youtube", "id1", "https://youtu.be/id1", "NVIDIA CEO", "", "Alex", 45.0, ch)
        c2 = CandidateVideo("youtube", "id2", "https://youtu.be/id2", "NVIDIA CEO Part 2 #shorts", "", "Alex", 50.0, ch)
        c3 = CandidateVideo("youtube", "id3", "https://youtu.be/id3", "NVIDIA CEO Pt. 3", "", "Alex", 40.0, ch)
        other = CandidateVideo("youtube", "id4", "https://youtu.be/id4", "Apple Story Part 1", "", "Alex", 40.0, ch)

        self.assertEqual(extract_part_info("NVIDIA CEO Part 2 #shorts"), ("nvidia ceo", 2))
        self.assertEqual(extract_part_info("Story (2/3)"), ("story", 2))

        # Picking Part 2 when Part 1 ("NVIDIA CEO") is unposted gathers all 3 in order.
        grouped = group_video_parts([c3, other, c2, c1], c2, set())
        self.assertEqual([c.video_id for c in grouped], ["id1", "id2", "id3"])

        # If Part 1 was already posted, only remaining unposted parts are returned in order.
        grouped_after_p1 = group_video_parts([c3, other, c2, c1], c2, {"youtube:id1"})
        self.assertEqual([c.video_id for c in grouped_after_p1], ["id2", "id3"])

    def test_download_series_returns_separate_parts_when_combine_false(self) -> None:
        from unittest.mock import patch
        from curator.sources import _download_series

        cfg = Config()
        ch = ChannelSource(name="Alex Clips 3", platform="youtube", url="https://www.youtube.com/@Alex_clips_3/shorts")
        c1 = CandidateVideo("youtube", "id1", "https://youtu.be/id1", "Story Part 1", "", "Alex", 30.0, ch)
        c2 = CandidateVideo("youtube", "id2", "https://youtu.be/id2", "Story Part 2", "", "Alex", 35.0, ch)

        def fake_dl(_cfg, cand):
            return DownloadedVideo(
                platform="youtube",
                video_id=cand.video_id,
                source_url=cand.url,
                channel_name=ch.name,
                channel_url=ch.url,
                niche="stories",
                original_title=cand.title,
                original_description="",
                uploader="Alex",
                duration=cand.duration,
                file_path=Path(f"/tmp/{cand.video_id}.mp4"),
            )

        with patch("curator.sources.download_candidate", side_effect=fake_dl):
            videos, _ = _download_series(cfg, [c1, c2], combine_parts=False)
        self.assertEqual([v.video_id for v in videos], ["id1", "id2"])
        self.assertEqual(videos[0].part_keys, ["youtube:id1"])
        self.assertEqual(videos[1].part_keys, ["youtube:id2"])

    def test_merge_video_files_combines_parts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            p1 = tmp_dir / "part1.mp4"
            p2 = tmp_dir / "part2.mp4"
            merged = tmp_dir / "full.mp4"
            for out_path, dur in ((p1, "1"), (p2, "1.5")):
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-f",
                        "lavfi",
                        "-i",
                        f"testsrc=duration={dur}:size=360x640:rate=15",
                        "-f",
                        "lavfi",
                        "-i",
                        f"sine=frequency=440:duration={dur}",
                        "-c:v",
                        "libx264",
                        "-pix_fmt",
                        "yuv420p",
                        "-c:a",
                        "aac",
                        str(out_path),
                    ],
                    capture_output=True,
                    check=True,
                )
            result = merge_video_files([p1, p2], merged)
            self.assertTrue(result.exists())
            w, h, duration = probe_video(result)
            self.assertEqual((w, h), (360, 640))
            self.assertGreater(duration, 2.2)


if __name__ == "__main__":
    unittest.main()
