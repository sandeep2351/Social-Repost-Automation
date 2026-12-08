"""Burn a clean, semi-transparent channel name watermark onto downloaded videos."""

import os
from pathlib import Path
import subprocess

from PIL import Image, ImageDraw

from .thumbnail import _font, probe_video

VALID_POSITIONS = {
    "bottom-right",
    "bottom-left",
    "top-right",
    "top-left",
    "center",
}


def _overlay_coords(position: str, margin_x: int, margin_y: int) -> str:
    pos = position.strip().lower()
    if pos == "top-left":
        return f"{margin_x}:{margin_y}"
    if pos == "top-right":
        return f"W-w-{margin_x}:{margin_y}"
    if pos == "bottom-left":
        return f"{margin_x}:H-h-{margin_y}"
    if pos == "center":
        return "(W-w)/2:(H-h)/2"
    return f"W-w-{margin_x}:H-h-{margin_y}"


def render_watermark_overlay(
    text: str,
    video_width: int,
    video_height: int,
    destination: Path,
) -> Path:
    """Render a transparent RGBA PNG badge containing the watermark text."""
    clean_text = " ".join((text or "").split()).strip()
    if not clean_text:
        raise ValueError("Watermark text cannot be empty")

    short_side = max(240, min(video_width, video_height))
    font_size = max(18, min(44, int(short_side * 0.032)))
    font = _font(font_size)

    probe_img = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    probe_draw = ImageDraw.Draw(probe_img)
    bbox = probe_draw.textbbox((0, 0), clean_text, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]

    pad_x = max(12, int(font_size * 0.55))
    pad_y = max(7, int(font_size * 0.32))
    canvas_w = text_w + pad_x * 2 + 4
    canvas_h = text_h + pad_y * 2 + 4

    badge = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(badge)
    radius = max(8, canvas_h // 3)
    draw.rounded_rectangle(
        (0, 0, canvas_w - 1, canvas_h - 1),
        radius=radius,
        fill=(10, 12, 18, 115),
        outline=(255, 255, 255, 45),
        width=1,
    )

    text_x = pad_x - bbox[0]
    text_y = pad_y - bbox[1]
    draw.text((text_x + 2, text_y + 2), clean_text, font=font, fill=(0, 0, 0, 175))
    draw.text((text_x, text_y), clean_text, font=font, fill=(255, 255, 255, 225))

    destination.parent.mkdir(parents=True, exist_ok=True)
    badge.save(destination, "PNG")
    return destination


def apply_watermark(
    video_path: Path,
    text: str,
    *,
    position: str = "bottom-right",
) -> Path:
    """Overlay a text watermark onto video_path in-place via ffmpeg."""
    clean_text = " ".join((text or "").split()).strip()
    if not clean_text:
        return video_path
    if not video_path.exists() or video_path.stat().st_size == 0:
        raise FileNotFoundError(f"Video file missing or empty: {video_path}")

    resolved_pos = position.strip().lower() if position else "bottom-right"
    if resolved_pos not in VALID_POSITIONS:
        resolved_pos = "bottom-right"

    width, height, _ = probe_video(video_path)
    margin_x = max(16, int(width * 0.032))
    margin_y = max(20, int(height * 0.038))
    overlay_xy = _overlay_coords(resolved_pos, margin_x, margin_y)

    overlay_png = video_path.with_name(f"{video_path.stem}.wm.png")
    temp_out = video_path.with_name(f"{video_path.stem}.watermarked{video_path.suffix}")

    try:
        render_watermark_overlay(clean_text, width, height, overlay_png)
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(video_path),
            "-i",
            str(overlay_png),
            "-filter_complex",
            f"[0:v]scale=trunc(iw/2)*2:trunc(ih/2)*2[base];[base][1:v]overlay={overlay_xy}:format=auto[v]",
            "-map",
            "[v]",
            "-map",
            "0:a?",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            str(temp_out),
        ]
        try:
            subprocess.run(cmd, capture_output=True, text=True, check=True)
        except subprocess.CalledProcessError:
            # Retry with AAC re-encode if the source audio stream cannot be copied into MP4.
            aac_cmd = [*cmd[:-4], "-c:a", "aac", "-b:a", "128k", *cmd[-3:]]
            subprocess.run(aac_cmd, capture_output=True, text=True, check=True)
        if not temp_out.exists() or temp_out.stat().st_size == 0:
            raise FileNotFoundError(f"Watermarked video missing or empty: {temp_out}")
        os.replace(temp_out, video_path)
    except Exception:
        temp_out.unlink(missing_ok=True)
        raise
    finally:
        overlay_png.unlink(missing_ok=True)

    return video_path
