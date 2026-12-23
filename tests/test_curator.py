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

    def test_fallback_metadata_excludes_source_credit(self) -> None:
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
        self.assertIn("Testing a new gadget on desk.", meta.description)
        self.assertNotIn("Source Credit", meta.description)
        self.assertNotIn("https://www.instagram.com/reel/reel123/", meta.description)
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

    def test_watermark_removal_skips_non_target_channel(self) -> None:
        from unittest.mock import patch
        from curator.run import remove_watermark_if_required

        with tempfile.TemporaryDirectory() as tmp:
            vid_path = Path(tmp) / "clip.mp4"
            vid_path.write_bytes(b"original-bytes")
            video = DownloadedVideo(
                platform="youtube",
                video_id="abc",
                source_url="https://youtu.be/abc",
                channel_name="Stories of Mano",
                channel_url="https://www.youtube.com/@StoriesofMano/shorts",
                niche="stories",
                original_title="Demo",
                original_description="",
                uploader="Stories of Mano",
                duration=20.0,
                file_path=vid_path,
            )
            with patch("curator.run.requests.post") as mock_post:
                remove_watermark_if_required(video)
                mock_post.assert_not_called()
            self.assertEqual(vid_path.read_bytes(), b"original-bytes")

    def test_watermark_removal_replaces_file_when_gateway_succeeds(self) -> None:
        from unittest.mock import MagicMock, patch
        from curator.run import remove_watermark_if_required

        with tempfile.TemporaryDirectory() as tmp:
            vid_path = Path(tmp) / "clip.mp4"
            vid_path.write_bytes(b"original-bytes")
            video = DownloadedVideo(
                platform="youtube",
                video_id="xyz",
                source_url="https://youtu.be/xyz",
                channel_name="Blazing Owl Telugu",
                channel_url="https://www.youtube.com/@BlazingOwlTelugu/shorts",
                niche="stories",
                original_title="Demo",
                original_description="",
                uploader="Blazing Owl Telugu",
                duration=20.0,
                file_path=vid_path,
            )
            fake_resp = MagicMock()
            fake_resp.status_code = 200
            fake_resp.headers = {"X-Watermark-Removed": "true", "X-Provider": "CleanVid"}
            fake_resp.content = b"cleaned-mp4-bytes"

            with (
                patch("curator.run._gateway_healthy", return_value=True),
                patch("curator.run.requests.post", return_value=fake_resp) as mock_post,
            ):
                remove_watermark_if_required(video)
                mock_post.assert_called_once()
            self.assertEqual(vid_path.read_bytes(), b"cleaned-mp4-bytes")

    def test_watermark_gateway_autostarts_when_local_unreachable(self) -> None:
        from unittest.mock import MagicMock, patch
        from curator.run import _ensure_gateway_url

        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.stderr = None

        with (
            patch("curator.run._free_local_port", return_value=54321),
            patch("curator.run.subprocess.Popen", return_value=fake_proc) as mock_popen,
            patch("curator.run._gateway_healthy", side_effect=[False, True]),
        ):
            with _ensure_gateway_url("http://localhost:8000") as resolved_url:
                self.assertEqual(resolved_url, "http://127.0.0.1:54321")
        mock_popen.assert_called_once()
        fake_proc.terminate.assert_called_once()

    def test_gateway_endpoints_and_provider_logic(self) -> None:
        import asyncio
        import importlib.util
        import io
        from unittest.mock import MagicMock, patch
        from fastapi import UploadFile

        gateway_path = Path(__file__).resolve().parents[1] / "watermarl-removal-gateway" / "gateway.py"
        spec = importlib.util.spec_from_file_location("watermark_gateway_test", gateway_path)
        assert spec and spec.loader
        gw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gw)

        health_payload = gw.health()
        self.assertEqual(health_payload["status"], "healthy")
        self.assertIn("cleanvid", health_payload["providers"])

        # Auth check
        upload_bad_auth = UploadFile(filename="clip.mp4", file=io.BytesIO(b"video-bytes"))
        with patch.object(gw, "GATEWAY_API_KEY", "secret-key"):
            unauth = asyncio.run(
                gw.remove_watermark(
                    video=upload_bad_auth,
                    source_url=None,
                    x=None,
                    y=None,
                    w=None,
                    h=None,
                    regions=None,
                    x_gateway_key="wrong",
                )
            )
        self.assertEqual(unauth.status_code, 401)

        # Fallback when all providers have no keys
        upload_ok = UploadFile(filename="clip.mp4", file=io.BytesIO(b"original-video-bytes"))
        with (
            patch.object(gw, "GATEWAY_API_KEY", ""),
            patch.object(gw, "CLEANVID_KEY", ""),
            patch.object(gw, "DEWATERMARK_KEY", ""),
            patch.object(gw, "ERASE_KEY", ""),
            patch.object(gw, "PIXMIND_KEY", ""),
        ):
            resp = asyncio.run(
                gw.remove_watermark(
                    video=upload_ok,
                    source_url=None,
                    x=None,
                    y=None,
                    w=None,
                    h=None,
                    regions=None,
                    x_gateway_key="",
                )
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers["X-Watermark-Removed"], "false")
        self.assertEqual(resp.headers["X-Fallback"], "true")
        self.assertEqual(resp.body, b"original-video-bytes")

        # poll_task unwraps nested data dict
        with patch.object(
            gw,
            "request_json",
            return_value={"code": 0, "data": {"status": "finished", "download_url": "https://example.com/out.mp4"}},
        ):
            res = gw.poll_task("https://example.com/poll", {}, {"finished"}, {"failed"})
        self.assertEqual(res["download_url"], "https://example.com/out.mp4")

        # dewatermark_remove submits task_id as multipart/form-data
        calls = []

        def fake_request_json(method, url, **kwargs):
            calls.append((method, url, kwargs))
            if url.endswith("/upload"):
                return {"task_id": "t1", "upload_signed_url": "https://upload.example.com"}
            if url.endswith("/tasks"):
                return {"status": "submitted"}
            if url.endswith("/tasks/t1"):
                return {"status": "COMPLETED", "download_signed_url": "https://download.example.com"}
            raise AssertionError(f"Unexpected URL: {url}")

        put_resp = MagicMock()
        put_resp.raise_for_status.return_value = None
        with (
            patch.object(gw, "DEWATERMARK_KEY", "test-key"),
            patch.object(gw, "request_json", side_effect=fake_request_json),
            patch.object(gw.HTTP, "put", return_value=put_resp),
            patch.object(gw, "download_video", return_value=b"cleaned-video"),
        ):
            out, provider = gw.dewatermark_remove(b"raw-video", "clip.mp4", {})

        self.assertEqual(out, b"cleaned-video")
        self.assertEqual(provider, "Dewatermark")
        submit_call = next(c for c in calls if c[1].endswith("/tasks"))
        self.assertIn("files", submit_call[2])
        self.assertNotIn("json", submit_call[2])

        # pixmind_remove uploads via temporary presign and resolves relative statusUrl
        pm_calls = []

        def fake_pm_request(method, url, **kwargs):
            pm_calls.append((method, url, kwargs))
            if url.endswith("/files/presign"):
                return {
                    "code": 1000,
                    "data": {
                        "uploadId": 77,
                        "uploadUrl": "https://r2.example.com/upload",
                        "fileUrl": "https://r2.example.com/file.mp4",
                    },
                }
            if url.endswith("/video/remove-watermark") or url.endswith("/video/remove-subtitles"):
                return {
                    "code": 1000,
                    "data": {
                        "taskId": "pm1",
                        "status": "processing",
                        "statusUrl": "/api-platform/v1/video/cleanup/tasks/pm1",
                    },
                }
            if url == "https://aihub-admin.aimix.pro/api-platform/v1/video/cleanup/tasks/pm1":
                return {
                    "code": 1000,
                    "data": {"status": "ready", "videoUrl": "https://cdn.example.com/pm_out.mp4"},
                }
            raise AssertionError(f"Unexpected PixMind URL: {url}")

        with (
            patch.object(gw, "PIXMIND_KEY", "pm-test-key"),
            patch.object(gw, "request_json", side_effect=fake_pm_request),
            patch.object(gw.HTTP, "put", return_value=put_resp),
            patch.object(gw, "download_video", return_value=b"pixmind-cleaned"),
        ):
            pm_out, pm_prov = gw.pixmind_remove(b"raw-video", "clip.mp4", {})
            self.assertEqual(pm_out, b"pixmind-cleaned")
            self.assertEqual(pm_prov, "PixMind")
            self.assertTrue(any(u.endswith("/video/remove-subtitles") for _, u, _ in pm_calls))

            pm_calls.clear()
            pm_out2, _ = gw.pixmind_remove(
                b"raw-video",
                "clip.mp4",
                {"regions": [{"x": 0.05, "y": 0.04, "w": 0.45, "h": 0.06, "start": 0, "end": 10}]},
            )
            self.assertEqual(pm_out2, b"pixmind-cleaned")
            wm_call = next(c for c in pm_calls if c[1].endswith("/video/remove-watermark"))
            self.assertEqual(wm_call[2]["json"]["temporaryUploadIds"], [77])
            self.assertIn("regions", wm_call[2]["json"])

    def test_download_video_url_retries_android_vr_on_bot_error(self) -> None:
        from unittest.mock import patch
        from curator.sources import download_video_url

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_mp4 = tmp_dir / "youtube_abc12345678.mp4"
            out_mp4.write_bytes(b"mp4-data")
            cfg = Config()
            cfg.output_dir = tmp_dir
            seen_opts: list[dict] = []

            def fake_extract(opts, url):
                seen_opts.append(opts)
                if len(seen_opts) == 1:
                    raise RuntimeError("ERROR: [youtube] abc12345678: Sign in to confirm you’re not a bot.")
                return (
                    {
                        "id": "abc12345678",
                        "title": "Recovered Video",
                        "description": "Test",
                        "uploader": "Demo",
                        "webpage_url": url,
                        "duration": 15,
                    },
                    out_mp4,
                )

            with patch("curator.sources._extract_ydl_video", side_effect=fake_extract):
                dl = download_video_url(cfg, "https://www.youtube.com/shorts/abc12345678")

            self.assertEqual(dl.video_id, "abc12345678")
            self.assertEqual(len(seen_opts), 2)
            self.assertEqual(
                seen_opts[1].get("extractor_args"),
                {"youtube": {"player_client": ["android_vr"]}},
            )

    def test_wireguard_config_parsing_and_dns_strip(self) -> None:
        from curator.vpn import load_wg_configs, parse_wg_configs, prepare_wg_conf

        conf_a = "[Interface]\nPrivateKey = A\nDNS = 1.1.1.1, 8.8.8.8\n[Peer]\nPublicKey = P1\n"
        conf_b = "[Interface]\nPrivateKey = B\n[Peer]\nPublicKey = P2\n"

        parsed_sep = parse_wg_configs(f"{conf_a}\n---\n{conf_b}")
        self.assertEqual(len(parsed_sep), 2)

        parsed_json = parse_wg_configs(json.dumps({"us": conf_a, "nl": conf_b}))
        self.assertEqual([c.name for c in parsed_json], ["us", "nl"])

        stripped, dns_ips = prepare_wg_conf(conf_a, has_resolvconf=False)
        self.assertEqual(dns_ips, ["1.1.1.1", "8.8.8.8"])
        self.assertNotIn("DNS =", stripped)

        kept, _ = prepare_wg_conf(conf_a, has_resolvconf=True)
        self.assertIn("DNS = 1.1.1.1, 8.8.8.8", kept)

        with tempfile.TemporaryDirectory() as tmp:
            wg_dir = Path(tmp)
            (wg_dir / "01_de.conf").write_text(conf_b, encoding="utf-8")
            loaded = load_wg_configs(configs_dir=wg_dir)
            self.assertEqual([c.name for c in loaded], ["01_de"])

    def test_pick_and_download_rotates_wireguard_on_bot_error(self) -> None:
        from unittest.mock import patch
        from curator.sources import pick_and_download
        from curator.vpn import WireGuardConfig, WireGuardRotator

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cfg = Config()
            cfg.channels_path = tmp_dir / "channels.json"
            cfg.channels_path.write_text(
                json.dumps(
                    {
                        "selection": {"platform_weights": {"youtube": 14, "instagram": 6}},
                        "channels": [
                            {
                                "name": "Demo YT",
                                "platform": "youtube",
                                "url": "https://www.youtube.com/@DemoYT/shorts",
                                "enabled": True,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            cfg.wg_configs = [
                WireGuardConfig("wg-us", "[Interface]\nPrivateKey=A\n[Peer]\nPublicKey=P1\n"),
                WireGuardConfig("wg-nl", "[Interface]\nPrivateKey=B\n[Peer]\nPublicKey=P2\n"),
            ]

            ch = ChannelSource("Demo YT", "youtube", "https://www.youtube.com/@DemoYT/shorts")
            cand = CandidateVideo("youtube", "vid12345678", "https://youtu.be/vid12345678", "Clip", "", "Demo YT", 15.0, ch)
            dl_video = DownloadedVideo(
                platform="youtube",
                video_id="vid12345678",
                source_url="https://youtu.be/vid12345678",
                channel_name="Demo YT",
                channel_url=ch.url,
                niche="",
                original_title="Clip",
                original_description="",
                uploader="Demo YT",
                duration=15.0,
                file_path=tmp_dir / "out.mp4",
            )

            wg_calls: list[tuple[str, str]] = []

            def fake_wg_quick(self_rot, action, target):
                wg_calls.append((action, self_rot._active_name or Path(target).name))
                return subprocess.CompletedProcess(["wg-quick"], 0, "", "")

            dl_attempts = 0

            def fake_download_series(*_args, **_kwargs):
                nonlocal dl_attempts
                dl_attempts += 1
                if dl_attempts == 1:
                    raise RuntimeError("ERROR: [youtube] vid12345678: Sign in to confirm you’re not a bot.")
                return [dl_video], False

            def fake_stage_conf(self_rot, _text):
                p = tmp_dir / "wgcurator.conf"
                self_rot._active_conf_path = p
                return str(p)

            with (
                patch("curator.vpn.shutil.which", return_value="/usr/bin/wg-quick"),
                patch("curator.vpn.WireGuardRotator._stage_conf", fake_stage_conf),
                patch("curator.vpn.WireGuardRotator._run_wg_quick", fake_wg_quick),
                patch("curator.vpn.WireGuardRotator._check_connectivity", return_value=True),
                patch("curator.sources.fetch_channel_candidates", return_value=[cand]),
                patch("curator.sources._download_series", side_effect=fake_download_series),
            ):
                result = pick_and_download(cfg, set(), platform_filter="youtube")

            self.assertEqual(len(result), 1)
            self.assertEqual(dl_attempts, 2)
            actions = [a for a, _ in wg_calls]
            # up (wg-us), down (wg-us), up (wg-nl), down (wg-nl on exit)
            self.assertEqual(actions, ["up", "down", "up", "down"])

    def test_apply_watermark_burns_top_left_glass_below_controls(self) -> None:
        from curator.watermark import apply_watermark

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            vid = tmp_dir / "sample.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=navy:s=360x640:d=1:r=15",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=1",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    str(vid),
                ],
                capture_output=True,
                check=True,
            )
            before_size = vid.stat().st_size
            out = apply_watermark(vid, "Chinni Kathalu 3D", position="top-left")
            self.assertEqual(out, vid)
            self.assertTrue(vid.exists())
            self.assertNotEqual(vid.stat().st_size, before_size)
            w, h, dur = probe_video(vid)
            self.assertEqual((w, h), (360, 640))
            self.assertGreater(dur, 0.8)

            # Verify top-left glass badge sits below top player icons (~9.5% y) and bottom-right stays clean.
            frame = tmp_dir / "check.png"
            subprocess.run(
                ["ffmpeg", "-y", "-i", str(vid), "-frames:v", "1", str(frame)],
                capture_output=True,
                check=True,
            )
            from PIL import Image

            img = Image.open(frame).convert("RGB")
            very_top = img.crop((0, 0, img.width, 45))
            top_left_below = img.crop((0, 50, img.width - 20, 140))
            bottom_right = img.crop((img.width // 2, img.height - 100, img.width, img.height))
            self.assertLess(max(hi for _, hi in very_top.getextrema()), 145)
            self.assertGreater(max(hi for _, hi in top_left_below.getextrema()), 160)
            self.assertLess(max(hi for _, hi in bottom_right.getextrema()), 145)

    def test_validate_credentials_fails_fast_on_expired_non_tty_tokens(self) -> None:
        from unittest.mock import patch

        from google.auth.exceptions import RefreshError

        from curator.google_auth import validate_credentials

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            client_secret = tmp_dir / "client_secret.json"
            drive_token = tmp_dir / "drive_token.json"
            youtube_token = tmp_dir / "youtube_token.json"
            client_secret.write_text('{"installed": {"client_id": "x"}}', encoding="utf-8")
            token_payload = json.dumps(
                {
                    "token": "expired",
                    "refresh_token": "r1",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "client_id": "x",
                    "client_secret": "s",
                    "expiry": "2020-01-01T00:00:00Z",
                }
            )
            drive_token.write_text(token_payload, encoding="utf-8")
            youtube_token.write_text(token_payload, encoding="utf-8")

            cfg = Config()
            cfg.client_secret = client_secret
            cfg.drive_token = drive_token
            cfg.youtube_token = youtube_token
            cfg.post_to_drive = True
            cfg.post_to_youtube = True

            with (
                patch("curator.google_auth.sys.stdin.isatty", return_value=False),
                patch(
                    "google.oauth2.credentials.Credentials.refresh",
                    side_effect=RefreshError("invalid_grant: Token has been expired or revoked."),
                ),
                patch("curator.google_auth.InstalledAppFlow.from_client_secrets_file") as mock_flow,
            ):
                errors = validate_credentials(cfg)

            self.assertEqual(len(errors), 2)
            self.assertIn("Google drive token", errors[0])
            self.assertIn("Google youtube token", errors[1])
            mock_flow.assert_not_called()

    def test_main_aborts_before_download_when_google_tokens_invalid(self) -> None:
        from unittest.mock import patch

        from curator import run as curator_run

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cfg = Config()
            cfg.client_secret = tmp_dir / "client_secret.json"
            cfg.drive_token = tmp_dir / "drive_token.json"
            cfg.youtube_token = tmp_dir / "youtube_token.json"
            for p in (cfg.client_secret, cfg.drive_token, cfg.youtube_token):
                p.write_text("{}", encoding="utf-8")
            cfg.post_to_drive = True
            cfg.post_to_youtube = True

            with (
                patch("curator.run.Config", return_value=cfg),
                patch("curator.run.shutil.which", return_value="/usr/bin/ffmpeg"),
                patch("curator.run.validate_credentials", return_value=["drive token expired"]),
                patch("curator.run.pick_and_download") as mock_download,
            ):
                rc = curator_run.main([])

            self.assertEqual(rc, 1)
            mock_download.assert_not_called()

    def test_build_instagram_caption_includes_links_tags_and_limit(self) -> None:
        from curator.publish import IG_CAPTION_MAX_LEN, build_instagram_caption

        caption = build_instagram_caption(
            title="Oil Lamp Twist",
            description=(
                "A gripping story.\n\n#Stories #Twist\n\n"
                "--- Source Credit ---\n"
                "Creator / Channel: Alex Clips 3 (Youtube)\n"
                "Channel URL: https://www.youtube.com/@Alex_clips_3/shorts\n"
                "Original Video: https://www.youtube.com/watch?v=vQkiitrRiow"
            ),
            tags=["Stories", "Telugu Shorts", "Mystery"],
            youtube_video_id="abc123XYZ00",
            youtube_channel_url="https://www.youtube.com/@Chinni-Kathalu-3D",
        )
        self.assertIn("Oil Lamp Twist", caption)
        self.assertIn("A gripping story.", caption)
        self.assertNotIn("Source Credit", caption)
        self.assertNotIn("Alex Clips 3", caption)
        self.assertNotIn("vQkiitrRiow", caption)
        self.assertIn("Watch on YouTube: https://www.youtube.com/watch?v=abc123XYZ00", caption)
        self.assertIn("YouTube Channel: https://www.youtube.com/@Chinni-Kathalu-3D", caption)
        self.assertIn("#TeluguShorts", caption)
        self.assertIn("#Mystery", caption)
        self.assertEqual(caption.lower().count("#stories"), 1)

        long_caption = build_instagram_caption(
            title="Title",
            description="x" * 3000,
            tags=["tag1"],
            youtube_video_id="abc123XYZ00",
            youtube_channel_url="https://www.youtube.com/@Chinni-Kathalu-3D",
        )
        self.assertLessEqual(len(long_caption), IG_CAPTION_MAX_LEN)
        self.assertIn("https://www.youtube.com/watch?v=abc123XYZ00", long_caption)

    def test_upload_instagram_reel_resumable_and_cover_fallback(self) -> None:
        from unittest.mock import MagicMock, patch

        from curator.publish import upload_instagram_reel

        with tempfile.TemporaryDirectory() as tmp:
            vid = Path(tmp) / "reel.mp4"
            vid.write_bytes(b"fake-mp4-bytes")

            cfg = Config()
            cfg.ig_user_id = "17841400000000000"
            cfg.ig_access_token = "tok123"
            cfg.ig_share_to_feed = True

            post_calls: list[tuple[str, dict]] = []

            def fake_post(url, **kwargs):
                resp = MagicMock()
                if url.endswith("/media"):
                    data = kwargs.get("data") or {}
                    post_calls.append(("media", dict(data)))
                    if "cover_url" in data:
                        resp.status_code = 400
                        resp.text = "cover fetch failed"
                    else:
                        resp.status_code = 200
                        resp.json.return_value = {
                            "id": "cont_1",
                            "uri": "https://rupload.facebook.com/ig-api-upload/v21.0/cont_1",
                        }
                    return resp
                if "rupload.facebook.com" in url:
                    post_calls.append(("rupload", dict(kwargs.get("headers") or {})))
                    resp.status_code = 200
                    return resp
                if url.endswith("/media_publish"):
                    post_calls.append(("publish", dict(kwargs.get("data") or {})))
                    resp.status_code = 200
                    resp.json.return_value = {"id": "ig_media_99"}
                    return resp
                raise AssertionError(f"Unexpected POST {url}")

            def fake_get(url, **kwargs):
                resp = MagicMock()
                resp.status_code = 200
                if url.endswith("/cont_1"):
                    resp.json.return_value = {"status_code": "FINISHED"}
                elif url.endswith("/ig_media_99"):
                    resp.json.return_value = {"permalink": "https://www.instagram.com/reel/XYZ/"}
                return resp

            with (
                patch("curator.publish._ensure_reel_compatible_mp4", return_value=(vid, False)),
                patch("curator.publish.requests.post", side_effect=fake_post),
                patch("curator.publish.requests.get", side_effect=fake_get),
            ):
                media_id, permalink = upload_instagram_reel(
                    cfg,
                    vid,
                    "Caption",
                    cover_url="https://example.com/thumb.jpg",
                )

            self.assertEqual(media_id, "ig_media_99")
            self.assertEqual(permalink, "https://www.instagram.com/reel/XYZ/")
            self.assertEqual([c[0] for c in post_calls], ["media", "media", "rupload", "publish"])
            self.assertIn("cover_url", post_calls[0][1])
            self.assertNotIn("cover_url", post_calls[1][1])
            self.assertEqual(post_calls[1][1]["thumb_offset"], "1000")

    def test_main_publishes_instagram_after_youtube_and_records_history(self) -> None:
        from unittest.mock import patch

        from curator import run as curator_run
        from curator.history import load_history
        from curator.metadata import VideoMetadata
        from curator.sources import DownloadedVideo

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            vid = tmp_dir / "clip.mp4"
            vid.write_bytes(b"video")

            cfg = Config()
            cfg.state_dir = tmp_dir / "state"
            cfg.history_path = cfg.state_dir / "posted_history.json"
            cfg.client_secret = tmp_dir / "client_secret.json"
            cfg.drive_token = tmp_dir / "drive_token.json"
            cfg.youtube_token = tmp_dir / "youtube_token.json"
            for p in (cfg.client_secret, cfg.drive_token, cfg.youtube_token):
                p.write_text("{}", encoding="utf-8")
            cfg.post_to_drive = True
            cfg.post_to_youtube = True
            cfg.post_to_instagram = True
            cfg.add_watermark = False
            cfg.ig_user_id = "17841400000000000"
            cfg.ig_access_token = "tok123"
            cfg.ig_youtube_channel_url = "https://www.youtube.com/@Chinni-Kathalu-3D"
            cfg.drive_token = tmp_dir / "drive_token.json"
            cfg.drive_token.write_text("{}", encoding="utf-8")

            dl = DownloadedVideo(
                platform="youtube",
                video_id="src123",
                source_url="https://www.youtube.com/watch?v=src123",
                channel_name="Demo Channel",
                channel_url="https://www.youtube.com/@demo/shorts",
                niche="stories",
                original_title="Demo",
                original_description="Desc",
                uploader="Demo",
                duration=30.0,
                tags=["Story", "Telugu"],
                file_path=vid,
            )
            meta = VideoMetadata(
                title="Curated Title",
                description="Curated desc\n\n--- Source Credit ---",
                tags=["Story", "Telugu"],
                thumbnail_headline="HOOK LINE",
                model_used="test",
            )
            call_order: list[str] = []

            rendered_kickers: list[str] = []

            def fake_thumb(_v, _h, kicker, thumb_out: Path):
                rendered_kickers.append(kicker)
                thumb_out.write_bytes(b"jpg")
                return thumb_out

            def fake_ig(_cfg, _path, caption, video_url=None, cover_url=None):
                call_order.append("instagram")
                self.assertIn("https://www.youtube.com/watch?v=yt_999", caption)
                self.assertIn("https://www.youtube.com/@Chinni-Kathalu-3D", caption)
                self.assertEqual(
                    video_url,
                    "https://drive.usercontent.google.com/download?id=drv_v1&export=download&confirm=t",
                )
                self.assertEqual(
                    cover_url,
                    "https://drive.usercontent.google.com/download?id=drv_ig_cov&export=download&confirm=t",
                )
                return ("ig_777", "https://www.instagram.com/reel/ig_777/")

            with (
                patch("curator.run.Config", return_value=cfg),
                patch("curator.run.shutil.which", return_value="/usr/bin/ffmpeg"),
                patch("curator.run.validate_credentials", return_value=[]),
                patch("curator.run.validate_instagram_credentials", return_value=[]),
                patch("curator.run.pick_and_download", return_value=[dl]),
                patch("curator.run.generate_metadata", return_value=meta),
                patch("curator.run.render_thumbnail", side_effect=fake_thumb),
                patch("curator.run.render_instagram_cover", side_effect=fake_thumb),
                patch("curator.run.ensure_folder", return_value="folder1"),
                patch("curator.run.upload_drive", side_effect=["drv_v1", "drv_t1", "drv_ig_cov"]),
                patch("curator.run.upload_youtube", side_effect=lambda *_a: call_order.append("youtube") or "yt_999"),
                patch("curator.run.make_drive_public_url", side_effect=lambda _c, fid: f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"),
                patch("curator.run.delete_drive_file") as mock_del_cov,
                patch("curator.run.upload_instagram_reel", side_effect=fake_ig),
            ):
                rc = curator_run.main([])

            self.assertEqual(rc, 0)
            self.assertEqual(rendered_kickers, ["Chinni Kathalu 3D", "Chinni Kathalu 3D"])
            mock_del_cov.assert_called_once()
            self.assertEqual(call_order, ["youtube", "instagram"])
            saved = load_history(cfg.history_path)["posted"]
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["youtube_video_id"], "yt_999")
            self.assertEqual(saved[0]["instagram_media_id"], "ig_777")

    def test_main_uploads_youtube_before_instagram_validation_and_records_on_ig_error(self) -> None:
        from unittest.mock import patch

        from curator import run as curator_run
        from curator.history import load_history
        from curator.metadata import VideoMetadata
        from curator.sources import DownloadedVideo

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            vid = tmp_dir / "clip.mp4"
            vid.write_bytes(b"video")

            cfg = Config()
            cfg.state_dir = tmp_dir / "state"
            cfg.history_path = cfg.state_dir / "posted_history.json"
            cfg.client_secret = tmp_dir / "client_secret.json"
            cfg.drive_token = tmp_dir / "drive_token.json"
            cfg.youtube_token = tmp_dir / "youtube_token.json"
            for p in (cfg.client_secret, cfg.drive_token, cfg.youtube_token):
                p.write_text("{}", encoding="utf-8")
            cfg.post_to_drive = True
            cfg.post_to_youtube = True
            cfg.post_to_instagram = True
            cfg.add_watermark = False
            cfg.ig_user_id = "17841400000000000"
            cfg.ig_access_token = "tok123"

            dl = DownloadedVideo(
                platform="youtube",
                video_id="src456",
                source_url="https://www.youtube.com/watch?v=src456",
                channel_name="Demo Channel",
                channel_url="https://www.youtube.com/@demo/shorts",
                niche="stories",
                original_title="Demo",
                original_description="Desc",
                uploader="Demo",
                duration=30.0,
                tags=["Story"],
                file_path=vid,
            )
            meta = VideoMetadata(
                title="Curated Title",
                description="Curated desc",
                tags=["Story"],
                thumbnail_headline="HOOK LINE",
                model_used="test",
            )

            def fake_thumb(_v, _h, _k, thumb_out: Path):
                thumb_out.write_bytes(b"jpg")
                return thumb_out

            with (
                patch("curator.run.Config", return_value=cfg),
                patch("curator.run.shutil.which", return_value="/usr/bin/ffmpeg"),
                patch("curator.run.validate_credentials", return_value=[]),
                patch("curator.run.validate_instagram_credentials", return_value=["API access blocked (5258005)"]),
                patch("curator.run.pick_and_download", return_value=[dl]),
                patch("curator.run.generate_metadata", return_value=meta),
                patch("curator.run.render_thumbnail", side_effect=fake_thumb),
                patch("curator.run.render_instagram_cover", side_effect=fake_thumb),
                patch("curator.run.ensure_folder", return_value="folder1"),
                patch("curator.run.upload_drive", side_effect=["drv_v2", "drv_t2"]),
                patch("curator.run.upload_youtube", return_value="yt_888"),
            ):
                with self.assertRaisesRegex(RuntimeError, "5258005"):
                    curator_run.main([])

            saved = load_history(cfg.history_path)["posted"]
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["youtube_video_id"], "yt_888")
            self.assertNotIn("instagram_media_id", saved[0])

    def test_pick_and_download_crawls_only_one_platform_and_one_random_account(self) -> None:
        from unittest.mock import patch

        from curator.sources import pick_and_download

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cfg = Config()
            cfg.channels_path = tmp_dir / "channels.json"
            cfg.channels_path.write_text(
                json.dumps(
                    {
                        "selection": {
                            "retry_other_channels_on_failure": False,
                            "retry_other_platforms": False,
                            "platform_weights": {"youtube": 14, "instagram": 6},
                        },
                        "channels": [
                            {"name": "YT1", "platform": "youtube", "url": "@yt1", "enabled": True},
                            {"name": "YT2", "platform": "youtube", "url": "@yt2", "enabled": True},
                            {"name": "IG1", "platform": "instagram", "url": "@ig1", "enabled": True},
                            {"name": "IG2", "platform": "instagram", "url": "@ig2", "enabled": True},
                        ],
                    }
                ),
                encoding="utf-8",
            )

            crawled: list[str] = []

            def fake_fetch(_cfg, ch, **_kwargs):
                crawled.append(ch.name)
                return []

            with (
                patch("curator.sources.fetch_channel_candidates", side_effect=fake_fetch),
                patch("curator.sources.choose_platform_order", return_value=["instagram", "youtube"]),
            ):
                with self.assertRaises(RuntimeError):
                    pick_and_download(cfg, set(), rng=random.Random(0))

            self.assertEqual(len(crawled), 1)
            self.assertIn(crawled[0], {"IG1", "IG2"})

    def test_youtube_to_instagram_backfill_skips_synced_and_publishes_oldest_first(self) -> None:
        from unittest.mock import patch

        from curator import youtube_to_instagram as backfill
        from curator.history import load_history, record_post
        from curator.sources import CandidateVideo, ChannelSource, DownloadedVideo

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cfg = Config()
            cfg.state_dir = tmp_dir / "state"
            cfg.history_path = cfg.state_dir / "posted_history.json"
            cfg.ig_backfill_history_path = cfg.state_dir / "ig_backfill_history.json"
            cfg.ig_user_id = "17841400000000000"
            cfg.ig_access_token = "tok123"
            cfg.ig_youtube_channel_url = "https://www.youtube.com/@Chinni-Kathalu-3D"
            cfg.drive_token = tmp_dir / "drive_token.json"
            cfg.drive_token.write_text("{}", encoding="utf-8")

            record_post(
                cfg.history_path,
                key="youtube:src_done",
                platform="youtube",
                channel_name="Ch",
                source_url="https://www.youtube.com/watch?v=src_done",
                title="Already Synced",
                drive_video_id=None,
                drive_thumb_id=None,
                youtube_video_id="yt_done",
                instagram_media_id="ig_existing",
            )
            record_post(
                cfg.history_path,
                key="youtube:src_pending",
                platform="youtube",
                channel_name="Ch",
                source_url="https://www.youtube.com/watch?v=src_pending",
                title="Needs Sync",
                drive_video_id=None,
                drive_thumb_id=None,
                youtube_video_id="yt_old",
            )

            ch = ChannelSource(name="Chinni", platform="youtube", url="https://www.youtube.com/@Chinni-Kathalu-3D/shorts")
            # YouTube returns newest-first: yt_new, yt_done, yt_old
            candidates = [
                CandidateVideo(platform="youtube", video_id="yt_new", url="https://www.youtube.com/watch?v=yt_new", title="New", description="", uploader="Chinni", duration=30.0, channel=ch),
                CandidateVideo(platform="youtube", video_id="yt_done", url="https://www.youtube.com/watch?v=yt_done", title="Done", description="", uploader="Chinni", duration=30.0, channel=ch),
                CandidateVideo(platform="youtube", video_id="yt_old", url="https://www.youtube.com/watch?v=yt_old", title="Old", description="", uploader="Chinni", duration=30.0, channel=ch),
            ]

            uploaded: list[tuple[str, str, str | None]] = []

            def fake_dl(_cfg, url):
                vid_id = url.split("v=")[-1]
                p = tmp_dir / f"{vid_id}.mp4"
                p.write_bytes(b"mp4")
                return DownloadedVideo(
                    platform="youtube",
                    video_id=vid_id,
                    source_url=url,
                    channel_name="Chinni Kathalu 3D",
                    channel_url="https://www.youtube.com/@Chinni-Kathalu-3D",
                    niche="stories",
                    original_title=f"Title {vid_id}",
                    original_description=f"Desc {vid_id}",
                    uploader="Chinni Kathalu 3D",
                    duration=30.0,
                    tags=["Telugu", "Shorts"],
                    file_path=p,
                )

            def fake_ig(_cfg, path: Path, caption: str, video_url=None, cover_url=None):
                uploaded.append((path.stem, caption, cover_url))
                return (f"ig_{path.stem}", f"https://www.instagram.com/reel/{path.stem}/")

            def fake_ig_cover(_v, _h, kicker, dest: Path):
                self.assertEqual(kicker, "Chinni Kathalu 3D")
                dest.write_bytes(b"igjpg")
                return dest

            with (
                patch("curator.youtube_to_instagram.Config", return_value=cfg),
                patch("curator.youtube_to_instagram.shutil.which", return_value="/usr/bin/ffmpeg"),
                patch("curator.youtube_to_instagram.validate_instagram_credentials", return_value=[]),
                patch("curator.youtube_to_instagram._fetch_shorts_list", return_value=candidates),
                patch("curator.youtube_to_instagram._download_with_vpn", side_effect=fake_dl),
                patch("curator.youtube_to_instagram.render_instagram_cover", side_effect=fake_ig_cover),
                patch("curator.youtube_to_instagram.ensure_folder", return_value="folder1"),
                patch("curator.youtube_to_instagram.upload_drive", side_effect=["tmp_drv_1", "tmp_cov_1", "tmp_drv_2", "tmp_cov_2"]),
                patch("curator.youtube_to_instagram.make_drive_public_url", side_effect=lambda _c, fid: f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"),
                patch("curator.youtube_to_instagram.delete_drive_file") as mock_del_drive,
                patch("curator.youtube_to_instagram.upload_instagram_reel", side_effect=fake_ig),
            ):
                rc = backfill.main(["--delay", "0"])

            self.assertEqual(mock_del_drive.call_count, 4)
            self.assertEqual(rc, 0)
            self.assertEqual([u[0] for u in uploaded], ["yt_old", "yt_new"])
            self.assertIn("https://www.youtube.com/watch?v=yt_old", uploaded[0][1])
            self.assertIn("https://www.youtube.com/@Chinni-Kathalu-3D", uploaded[0][1])
            self.assertEqual(
                uploaded[0][2],
                "https://drive.usercontent.google.com/download?id=tmp_cov_1&export=download&confirm=t",
            )

            backfill_items = load_history(cfg.ig_backfill_history_path)["posted"]
            self.assertEqual([x["youtube_video_id"] for x in backfill_items], ["yt_old", "yt_new"])
            posted_items = load_history(cfg.history_path)["posted"]
            self.assertEqual(posted_items[1]["instagram_media_id"], "ig_yt_old")

    def test_instagram_vertical_cover_renders_1080x1920_and_strips_non_ascii(self) -> None:
        from PIL import Image

        from curator.thumbnail import render_instagram_cover

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for label, size in (("portrait", "360x640"), ("landscape", "640x360")):
                vid = tmp_dir / f"{label}.mp4"
                cov = tmp_dir / f"{label}.ig.jpg"
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-f",
                        "lavfi",
                        "-i",
                        f"testsrc=duration=1:size={size}:rate=15",
                        "-pix_fmt",
                        "yuv420p",
                        str(vid),
                    ],
                    capture_output=True,
                    check=True,
                )
                out = render_instagram_cover(vid, "తెలుగు కథ", "Chinni Kathalu 3D", cov)
                self.assertTrue(out.exists())
                with Image.open(out) as img:
                    self.assertEqual(img.size, (1080, 1920))


if __name__ == "__main__":
    unittest.main()
