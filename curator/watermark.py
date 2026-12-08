"""Burn a clean, frosted-glass channel name watermark onto downloaded videos."""

import os
from pathlib import Path
import subprocess

from PIL import Image, ImageDraw

from .thumbnail import _font, probe_video

VALID_POSITIONS = {
    "top-left",
    "top-right",
    "bottom-left",
    "bottom-right",
    "center",
}


def parse_positions(position: str) -> list[str]:
    """Parse one or more comma-separated watermark positions, preserving order."""
    items: list[str] = []
    for raw in (position or "top-left").split(","):
        pos = raw.strip().lower()
        if pos in VALID_POSITIONS and pos not in items:
            items.append(pos)
    return items or ["top-left"]


def _resolve_box_coords(
    position: str,
    video_w: int,
    video_h: int,
    badge_w: int,
    badge_h: int,
    margin_x: int,
    margin_y: int,
) -> tuple[int, int]:
    pos = position.strip().lower()
    if pos == "top-right":
        x = video_w - badge_w - margin_x
        y = margin_y
    elif pos == "bottom-left":
        x = margin_x
        y = video_h - badge_h - margin_y
    elif pos == "bottom-right":
        x = video_w - badge_w - margin_x
        y = video_h - badge_h - margin_y
    elif pos == "center":
        x = (video_w - badge_w) // 2
        y = (video_h - badge_h) // 2
    else:  # top-left
        x = margin_x
        y = margin_y

    x = max(0, min(x, max(0, video_w - badge_w)))
    y = max(0, min(y, max(0, video_h - badge_h)))
    return x, y


def _measure_badge(
    clean_text: str,
    video_width: int,
    video_height: int,
) -> tuple:
    short_side = max(240, min(video_width, video_height))
    font_size = max(22, min(64, int(short_side * 0.044)))
    max_badge_w = max(120, int(video_width * 0.85))

    probe_img = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    probe_draw = ImageDraw.Draw(probe_img)
    while True:
        font = _font(font_size)
        bbox = probe_draw.textbbox((0, 0), clean_text, font=font)
        text_w = bbox[2] - bbox[0]
        text_h = bbox[3] - bbox[1]
        pad_x = max(14, int(font_size * 0.56))
        pad_y = max(8, int(font_size * 0.36))
        canvas_w = text_w + pad_x * 2 + 4
        if canvas_w <= max_badge_w or font_size <= 16:
            break
        font_size -= 2

    canvas_w = min(video_width, canvas_w)
    canvas_h = min(video_height, text_h + pad_y * 2 + 4)
    radius = max(10, canvas_h // 3)
    text_x = pad_x - bbox[0]
    text_y = pad_y - bbox[1]
    return font, canvas_w, canvas_h, radius, text_x, text_y


def render_glass_watermark_assets(
    text: str,
    video_width: int,
    video_height: int,
    mask_path: Path,
    overlay_path: Path,
) -> tuple[int, int]:
    """Render a rounded-pill mask and transparent glass overlay so background shows through words."""
    clean_text = " ".join((text or "").split()).strip()
    if not clean_text:
        raise ValueError("Watermark text cannot be empty")

    font, canvas_w, canvas_h, radius, text_x, text_y = _measure_badge(
        clean_text, video_width, video_height
    )

    mask = Image.new("L", (canvas_w, canvas_h), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, canvas_w - 1, canvas_h - 1),
        radius=radius,
        fill=255,
    )

    # Smoked-grey frosted-glass tint + subtle rim + crisp light text so it pops on bright and dark scenes.
    overlay = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    draw.rounded_rectangle(
        (0, 0, canvas_w - 1, canvas_h - 1),
        radius=radius,
        fill=(18, 20, 28, 88),
        outline=(255, 255, 255, 85),
        width=2,
    )
    draw.text((text_x + 2, text_y + 2), clean_text, font=font, fill=(0, 0, 0, 130))
    draw.text((text_x, text_y), clean_text, font=font, fill=(245, 247, 250, 205))

    mask_path.parent.mkdir(parents=True, exist_ok=True)
    overlay_path.parent.mkdir(parents=True, exist_ok=True)
    mask.save(mask_path, "PNG")
    overlay.save(overlay_path, "PNG")
    return canvas_w, canvas_h


def render_pill_watermark_overlay(
    text: str,
    video_width: int,
    video_height: int,
    destination: Path,
) -> tuple[int, int]:
    """Render the standard dark-pill watermark badge PNG."""
    clean_text = " ".join((text or "").split()).strip()
    if not clean_text:
        raise ValueError("Watermark text cannot be empty")

    font, canvas_w, canvas_h, radius, text_x, text_y = _measure_badge(
        clean_text, video_width, video_height
    )

    badge = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(badge)
    draw.rounded_rectangle(
        (0, 0, canvas_w - 1, canvas_h - 1),
        radius=radius,
        fill=(10, 12, 18, 115),
        outline=(255, 255, 255, 45),
        width=1,
    )
    draw.text((text_x + 2, text_y + 2), clean_text, font=font, fill=(0, 0, 0, 175))
    draw.text((text_x, text_y), clean_text, font=font, fill=(255, 255, 255, 225))

    destination.parent.mkdir(parents=True, exist_ok=True)
    badge.save(destination, "PNG")
    return canvas_w, canvas_h


def apply_watermark(
    video_path: Path,
    text: str,
    *,
    position: str = "top-left",
) -> Path:
    """Overlay watermarks onto video_path in-place in a single ffmpeg pass."""
    clean_text = " ".join((text or "").split()).strip()
    if not clean_text:
        return video_path
    if not video_path.exists() or video_path.stat().st_size == 0:
        raise FileNotFoundError(f"Video file missing or empty: {video_path}")

    positions = parse_positions(position)
    raw_w, raw_h, _ = probe_video(video_path)
    width = max(2, raw_w - (raw_w % 2))
    height = max(2, raw_h - (raw_h % 2))
    margin_x = max(14, int(width * 0.032))
    # Leave extra top clearance on portrait Shorts/Reels so the badge sits below player Play/Sound buttons.
    is_portrait = height > width
    top_margin_y = max(24, int(height * (0.095 if is_portrait else 0.045)))
    bottom_margin_y = max(16, int(height * 0.038))

    temp_files: list[Path] = []
    temp_out = video_path.with_name(f"{video_path.stem}.watermarked{video_path.suffix}")

    try:
        inputs: list[str] = ["-i", str(video_path)]
        filter_steps: list[str] = [f"[0:v]scale={width}:{height}[cur0]"]
        cur_label = "cur0"
        input_idx = 1
        step_idx = 0

        for pos in positions:
            pos_margin_y = top_margin_y if pos.startswith("top-") else bottom_margin_y
            if pos == "bottom-right":
                pill_png = video_path.with_name(f"{video_path.stem}.wm.{step_idx}.png")
                temp_files.append(pill_png)
                badge_w, badge_h = render_pill_watermark_overlay(
                    clean_text, width, height, pill_png
                )
                pos_x, pos_y = _resolve_box_coords(
                    pos, width, height, badge_w, badge_h, margin_x, pos_margin_y
                )
                inputs.extend(["-i", str(pill_png)])
                next_label = f"cur{step_idx + 1}"
                filter_steps.append(
                    f"[{cur_label}][{input_idx}:v]overlay={pos_x}:{pos_y}:format=auto[{next_label}]"
                )
                cur_label = next_label
                input_idx += 1
                step_idx += 1
            else:
                # Top-left (and other glass placements) use frosted glass + translucent text.
                mask_png = video_path.with_name(f"{video_path.stem}.wm.{step_idx}.mask.png")
                glass_png = video_path.with_name(f"{video_path.stem}.wm.{step_idx}.glass.png")
                temp_files.extend([mask_png, glass_png])
                badge_w, badge_h = render_glass_watermark_assets(
                    clean_text, width, height, mask_png, glass_png
                )
                pos_x, pos_y = _resolve_box_coords(
                    pos, width, height, badge_w, badge_h, margin_x, pos_margin_y
                )
                inputs.extend(["-i", str(mask_png), "-i", str(glass_png)])
                mask_in = input_idx
                glass_in = input_idx + 1
                main_lbl = f"main{step_idx}"
                bg_lbl = f"bg{step_idx}"
                blur_lbl = f"blur{step_idx}"
                m_lbl = f"mask{step_idx}"
                gbg_lbl = f"gbg{step_idx}"
                pill_lbl = f"pill{step_idx}"
                next_label = f"cur{step_idx + 1}"
                filter_steps.extend(
                    [
                        f"[{cur_label}]split=2[{main_lbl}][{bg_lbl}]",
                        f"[{bg_lbl}]crop={badge_w}:{badge_h}:{pos_x}:{pos_y},format=rgba,boxblur={max(1, min(4, badge_h // 4))}:1[{blur_lbl}]",
                        f"[{mask_in}:v]format=gray[{m_lbl}]",
                        f"[{blur_lbl}][{m_lbl}]alphamerge[{gbg_lbl}]",
                        f"[{gbg_lbl}][{glass_in}:v]overlay=0:0:format=auto[{pill_lbl}]",
                        f"[{main_lbl}][{pill_lbl}]overlay={pos_x}:{pos_y}:format=auto[{next_label}]",
                    ]
                )
                cur_label = next_label
                input_idx += 2
                step_idx += 1

        def _make_cmd(audio_opts: list[str]) -> list[str]:
            return [
                "ffmpeg",
                "-y",
                *inputs,
                "-filter_complex",
                ";".join(filter_steps),
                "-map",
                f"[{cur_label}]",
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
                *audio_opts,
                "-movflags",
                "+faststart",
                str(temp_out),
            ]

        try:
            subprocess.run(_make_cmd(["-c:a", "copy"]), capture_output=True, text=True, check=True)
        except subprocess.CalledProcessError:
            subprocess.run(
                _make_cmd(["-c:a", "aac", "-b:a", "128k"]),
                capture_output=True,
                text=True,
                check=True,
            )

        if not temp_out.exists() or temp_out.stat().st_size == 0:
            raise FileNotFoundError(f"Watermarked video missing or empty: {temp_out}")
        os.replace(temp_out, video_path)
    except Exception:
        temp_out.unlink(missing_ok=True)
        raise
    finally:
        for path in temp_files:
            path.unlink(missing_ok=True)

    return video_path
