"""Extract a frame from the video and render a 1280x720 thumbnail with bold AI text."""

import json
from pathlib import Path
import re
import subprocess

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Impact.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    )
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def probe_video(video_path: Path) -> tuple[int, int, float]:
    """Return (width, height, duration_seconds) via ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_streams",
        "-show_format",
        str(video_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        return (1280, 720, 10.0)
    try:
        info = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return (1280, 720, 10.0)

    width, height = 1280, 720
    for stream in info.get("streams") or []:
        if stream.get("codec_type") == "video":
            width = int(stream.get("width") or 1280)
            height = int(stream.get("height") or 720)
            break
    duration = float((info.get("format") or {}).get("duration") or 10.0)
    return (width, height, duration)


def extract_frame(video_path: Path, frame_path: Path) -> Path:
    """Extract one sharp representative frame from the video using ffmpeg."""
    _, _, duration = probe_video(video_path)
    seek_sec = max(0.5, min(duration * 0.25, 12.0)) if duration > 2.0 else 0.0
    frame_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{seek_sec:.2f}",
        "-i",
        str(video_path),
        "-vf",
        "thumbnail=60",
        "-frames:v",
        "1",
        str(frame_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not frame_path.exists():
        # Simpler fallback without thumbnail filter or seek.
        fallback_cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            str(frame_path),
        ]
        subprocess.run(fallback_cmd, capture_output=True, text=True, check=True)
    return frame_path


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = word if not current else f"{current} {word}"
        bbox = draw.textbbox((0, 0), trial, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [text]


def _draw_shadowed_lines(
    draw: ImageDraw.ImageDraw,
    lines: list[str],
    x: int,
    start_y: int,
    font,
    line_height: int,
    fill=(255, 255, 255),
) -> None:
    for idx, line in enumerate(lines[:4]):
        y = start_y + idx * line_height
        draw.text((x + 4, y + 4), line, font=font, fill=(0, 0, 0, 220))
        draw.text((x, y), line, font=font, fill=fill)


def _ascii_text(raw: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9\s!?.,'&·•-]+", " ", raw or "")
    collapsed = " ".join(cleaned.split()).strip()
    return collapsed.upper() if len(re.sub(r"[^A-Za-z0-9]", "", collapsed)) >= 2 else fallback


def _draw_centered_shadowed_lines(
    draw: ImageDraw.ImageDraw,
    lines: list[str],
    center_x: int,
    start_y: int,
    font,
    line_height: int,
    fill=(255, 255, 255),
) -> None:
    for idx, line in enumerate(lines[:4]):
        y = start_y + idx * line_height
        bbox = draw.textbbox((0, 0), line, font=font)
        x = center_x - (bbox[2] - bbox[0]) // 2
        draw.text((x + 4, y + 4), line, font=font, fill=(0, 0, 0, 230))
        draw.text((x, y), line, font=font, fill=fill)


def _apply_bottom_center_scrim(canvas: Image.Image) -> Image.Image:
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    h = canvas.height
    # Darken the middle-to-lower safe zone so text pops on both Reels (9:16) and Profile grid (3:4 / 1:1).
    for y in range(int(h * 0.28), int(h * 0.85)):
        progress = (y - h * 0.28) / (h * 0.57)
        peak = 1.0 - abs(progress - 0.58) * 1.4
        alpha = max(35, min(205, int(205 * max(0.2, peak))))
        odraw.line([(0, y), (canvas.width, y)], fill=(6, 10, 20, alpha))
    return Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")


def render_instagram_cover(
    video_path: Path,
    headline: str,
    kicker: str,
    destination: Path,
) -> Path:
    """Create a 1080x1920 vertical Instagram Reels cover with text centered inside the grid safe zone."""
    raw_frame_path = destination.with_suffix(".ig_frame.jpg")
    extract_frame(video_path, raw_frame_path)

    try:
        frame = Image.open(raw_frame_path).convert("RGB")
        fw, fh = frame.size
        target_w, target_h = 1080, 1920

        if fw > fh:
            # Landscape video: blurred backdrop + crisp 16:9 preview inside upper-center safe zone.
            bg = ImageOps.fit(frame, (target_w, target_h), method=Image.Resampling.LANCZOS)
            bg = bg.filter(ImageFilter.GaussianBlur(radius=28))
            bg = ImageEnhance.Brightness(bg).enhance(0.45)
            inset_w = 940
            inset_h = int(inset_w * (fh / max(1, fw)))
            inset = ImageOps.fit(frame, (inset_w, inset_h), method=Image.Resampling.LANCZOS)
            paste_x = (target_w - inset_w) // 2
            paste_y = 480
            draw_bg = ImageDraw.Draw(bg)
            draw_bg.rectangle(
                (paste_x - 4, paste_y - 4, paste_x + inset_w + 4, paste_y + inset_h + 4),
                fill=(247, 165, 49),
            )
            bg.paste(inset, (paste_x, paste_y))
            canvas = _apply_bottom_center_scrim(bg)
        else:
            base = ImageOps.fit(frame, (target_w, target_h), method=Image.Resampling.LANCZOS)
            canvas = _apply_bottom_center_scrim(base)

        draw = ImageDraw.Draw(canvas)
        center_x = target_w // 2
        text_max_w = 880

        headline_text = _ascii_text(headline, "WATCH THIS STORY")
        font_size = 82
        lines: list[str] = []
        while font_size >= 46:
            h_font = _font(font_size)
            lines = _wrap_text(draw, headline_text, h_font, text_max_w)
            if len(lines) <= 4:
                break
            font_size -= 6
        h_font = _font(font_size)
        line_height = int(font_size * 1.2)
        block_h = len(lines[:4]) * line_height

        # Center the pill + headline block cleanly inside y=600..1360 (visible in 1:1, 3:4, and 9:16).
        kicker_font = _font(32)
        kicker_text = _ascii_text(kicker, "CHINNI KATHALU 3D")[:32]
        kb = draw.textbbox((0, 0), kicker_text, font=kicker_font)
        pill_w = (kb[2] - kb[0]) + 40
        pill_h = (kb[3] - kb[1]) + 22
        pill_x = center_x - pill_w // 2

        total_block_h = pill_h + 30 + block_h + 28
        top_y = max(560, min(920, (target_h - total_block_h) // 2 + 120))
        draw.rounded_rectangle(
            (pill_x, top_y, pill_x + pill_w, top_y + pill_h),
            radius=12,
            fill=(247, 165, 49),
        )
        draw.text((pill_x + 20 - kb[0], top_y + 11 - kb[1]), kicker_text, font=kicker_font, fill=(10, 12, 16))

        headline_y = top_y + pill_h + 30
        _draw_centered_shadowed_lines(draw, lines, center_x, headline_y, h_font, line_height)

        bar_y = headline_y + block_h + 20
        draw.rectangle((center_x - 160, bar_y, center_x + 160, bar_y + 8), fill=(247, 165, 49))

        destination.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(destination, "JPEG", quality=92, optimize=True)
    finally:
        if raw_frame_path.exists():
            raw_frame_path.unlink(missing_ok=True)

    return destination
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    for x in range(width_px):
        alpha = int(210 * (1.0 - (x / width_px)) ** 1.35)
        odraw.line([(x, 0), (x, canvas.height)], fill=(6, 10, 20, alpha))
    return Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")


def _apply_left_scrim(canvas: Image.Image, width_px: int = 860) -> Image.Image:
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    for x in range(width_px):
        alpha = int(210 * (1.0 - (x / width_px)) ** 1.35)
        odraw.line([(x, 0), (x, canvas.height)], fill=(6, 10, 20, alpha))
    return Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")


def render_thumbnail(
    video_path: Path,
    headline: str,
    kicker: str,
    destination: Path,
) -> Path:
    """Create a 1280x720 YouTube thumbnail from an extracted video frame + bold AI headline."""
    raw_frame_path = destination.with_suffix(".frame.jpg")
    extract_frame(video_path, raw_frame_path)

    try:
        frame = Image.open(raw_frame_path).convert("RGB")
        fw, fh = frame.size
        target_w, target_h = 1280, 720

        if fw >= fh:
            # Landscape: fill 1280x720 and darken the left half for crisp headline readability.
            base = ImageOps.fit(frame, (target_w, target_h), method=Image.Resampling.LANCZOS)
            canvas = _apply_left_scrim(base, width_px=920)
            text_x = 72
            text_max_w = 760
        else:
            # Portrait/Square (Shorts/Reels): blurred dark backdrop + crisp framed clip on the right.
            bg = ImageOps.fit(frame, (target_w, target_h), method=Image.Resampling.LANCZOS)
            bg = bg.filter(ImageFilter.GaussianBlur(radius=24))
            bg = ImageEnhance.Brightness(bg).enhance(0.42)

            inset_h = 640
            inset_w = min(460, max(280, int(inset_h * (fw / max(1, fh)))))
            inset = ImageOps.fit(frame, (inset_w, inset_h), method=Image.Resampling.LANCZOS)

            paste_x = target_w - inset_w - 64
            paste_y = (target_h - inset_h) // 2

            # Subtle accent frame behind the vertical video preview.
            draw_bg = ImageDraw.Draw(bg)
            draw_bg.rectangle(
                (paste_x - 5, paste_y - 5, paste_x + inset_w + 5, paste_y + inset_h + 5),
                fill=(247, 165, 49),
            )
            bg.paste(inset, (paste_x, paste_y))
            canvas = bg
            text_x = 68
            text_max_w = paste_x - text_x - 48

        draw = ImageDraw.Draw(canvas)
        kicker_font = _font(30)
        kicker_text = _ascii_text(kicker, "CHINNI KATHALU 3D")[:36]
        kb = draw.textbbox((0, 0), kicker_text, font=kicker_font)
        pill_w = (kb[2] - kb[0]) + 36
        pill_h = (kb[3] - kb[1]) + 22
        draw.rounded_rectangle(
            (text_x, 76, text_x + pill_w, 76 + pill_h),
            radius=10,
            fill=(247, 165, 49),
        )
        draw.text((text_x + 18 - kb[0], 84 - kb[1]), kicker_text, font=kicker_font, fill=(10, 12, 16))

        headline_text = _ascii_text(headline, "WATCH THIS STORY")
        font_size = 86
        lines: list[str] = []
        while font_size >= 48:
            h_font = _font(font_size)
            lines = _wrap_text(draw, headline_text, h_font, text_max_w)
            if len(lines) <= 4:
                break
            font_size -= 8
        h_font = _font(font_size)
        line_height = int(font_size * 1.18)
        block_h = len(lines[:4]) * line_height
        start_y = max(170, (target_h - block_h) // 2 + 10)
        _draw_shadowed_lines(draw, lines, text_x, start_y, h_font, line_height)

        # Bottom accent bar
        draw.rectangle((text_x, 628, text_x + min(340, text_max_w), 636), fill=(247, 165, 49))

        destination.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(destination, "JPEG", quality=90, optimize=True)
    finally:
        if raw_frame_path.exists():
            raw_frame_path.unlink(missing_ok=True)

    return destination
