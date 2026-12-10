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


if __name__ == "__main__":
    unittest.main()
