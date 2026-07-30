from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


CANVAS_WIDTH = 1080
SIDE_MARGIN = 64
CONTENT_WIDTH = CANVAS_WIDTH - SIDE_MARGIN * 2
MAX_SINGLE_IMAGE_HEIGHT = 30000
BACKGROUND = "#F4F5F7"
CARD = "#FFFFFF"
PRIMARY = "#1F2329"
SECONDARY = "#7A828E"
ACCENT = "#F5A623"
FONT_REGULAR = Path(r"C:\Windows\Fonts\msyh.ttc")
FONT_BOLD = Path(r"C:\Windows\Fonts\msyhbd.ttc")
FONT_EMOJI = Path(r"C:\Windows\Fonts\seguiemj.ttf")


def font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    if not path.exists():
        raise RuntimeError(f"Chinese font not found: {path}")
    return ImageFont.truetype(str(path), size=size)


def character_font(
    character: str,
    body_font: ImageFont.FreeTypeFont,
    emoji_font: ImageFont.FreeTypeFont,
) -> ImageFont.FreeTypeFont:
    return emoji_font if ord(character) > 0xFFFF else body_font


def wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    body_font: ImageFont.FreeTypeFont,
    emoji_font: ImageFont.FreeTypeFont,
) -> list[str]:
    lines: list[str] = []
    for paragraph in text.replace("\r\n", "\n").split("\n"):
        if not paragraph:
            lines.append("")
            continue
        current = ""
        current_width = 0.0
        for character in paragraph:
            glyph_width = draw.textlength(character, font=character_font(character, body_font, emoji_font))
            if current and current_width + glyph_width > CONTENT_WIDTH:
                lines.append(current)
                current = character
                current_width = glyph_width
            else:
                current += character
                current_width += glyph_width
        if current:
            lines.append(current)
    while lines and not lines[-1]:
        lines.pop()
    return lines


def draw_mixed_line(
    draw: ImageDraw.ImageDraw,
    position: tuple[int, int],
    text: str,
    body_font: ImageFont.FreeTypeFont,
    emoji_font: ImageFont.FreeTypeFont,
) -> None:
    x, y = position
    for character in text:
        glyph_font = character_font(character, body_font, emoji_font)
        if glyph_font is emoji_font:
            draw.text((x, y), character, font=glyph_font, embedded_color=True)
        else:
            draw.text((x, y), character, font=glyph_font, fill=PRIMARY)
        x += draw.textlength(character, font=glyph_font)


def render(payload: dict, output_path: Path) -> dict:
    title_font = font(FONT_BOLD, 34)
    author_font = font(FONT_BOLD, 28)
    meta_font = font(FONT_REGULAR, 22)
    body_font = font(FONT_REGULAR, 30)
    footer_font = font(FONT_REGULAR, 20)
    emoji_font = font(FONT_EMOJI, 30)

    scratch = Image.new("RGB", (CANVAS_WIDTH, 100), CARD)
    scratch_draw = ImageDraw.Draw(scratch)
    lines = wrap_text(scratch_draw, str(payload["text"]), body_font, emoji_font)
    line_height = 48
    paragraph_gap = 8
    body_height = sum(line_height + (paragraph_gap if not line else 0) for line in lines)
    prepared_images: list[Image.Image] = []
    images_height = 0
    for raw_path in payload.get("images", []):
        image_path = Path(raw_path).expanduser().resolve(strict=True)
        with Image.open(image_path) as source:
            original = source.convert("RGB")
        if original.width > CONTENT_WIDTH:
            target_height = max(1, round(original.height * CONTENT_WIDTH / original.width))
            original = original.resize((CONTENT_WIDTH, target_height), Image.Resampling.LANCZOS)
        prepared_images.append(original)
        images_height += original.height + 24
    header_height = 186
    footer_height = 72
    total_height = 48 + header_height + body_height + images_height + footer_height + 48
    if total_height > MAX_SINGLE_IMAGE_HEIGHT:
        raise RuntimeError(
            f"Post requires multiple images ({total_height}px > {MAX_SINGLE_IMAGE_HEIGHT}px); "
            "split rendering is not enabled yet."
        )

    image = Image.new("RGB", (CANVAS_WIDTH, total_height), BACKGROUND)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        (32, 32, CANVAS_WIDTH - 32, total_height - 32),
        radius=22,
        fill=CARD,
    )

    y = 70
    draw.text((SIDE_MARGIN, y), str(payload.get("group", "知识星球")), font=title_font, fill=PRIMARY)
    y += 58
    draw.ellipse((SIDE_MARGIN, y, SIDE_MARGIN + 54, y + 54), fill=ACCENT)
    initials = str(payload.get("author", "星主")).strip()[:1] or "星"
    initials_width = draw.textlength(initials, font=author_font)
    draw.text(
        (SIDE_MARGIN + 27 - initials_width / 2, y + 7),
        initials,
        font=author_font,
        fill="#FFFFFF",
    )
    author = str(payload.get("author", "星主")).splitlines()[0]
    draw.text((SIDE_MARGIN + 72, y - 1), author, font=author_font, fill=PRIMARY)
    draw.text((SIDE_MARGIN + 72, y + 34), str(payload.get("date", "")), font=meta_font, fill=SECONDARY)
    y += 86
    draw.line((SIDE_MARGIN, y, CANVAS_WIDTH - SIDE_MARGIN, y), fill="#E8EAED", width=2)
    y += 30

    for line in lines:
        if line:
            draw_mixed_line(draw, (SIDE_MARGIN, y), line, body_font, emoji_font)
            y += line_height
        else:
            y += line_height + paragraph_gap

    if prepared_images:
        y += 16
        for attached_image in prepared_images:
            image.paste(attached_image, (SIDE_MARGIN, y))
            y += attached_image.height + 24

    y += 16
    draw.line((SIDE_MARGIN, y, CANVAS_WIDTH - SIDE_MARGIN, y), fill="#E8EAED", width=2)
    y += 22
    draw.text((SIDE_MARGIN, y), "原贴内容 · 自动生成预览", font=footer_font, fill=SECONDARY)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(output_path, format="PNG", optimize=True)
    fingerprint_source = "\n".join(
        [str(payload.get("author", "")), str(payload.get("date", "")), str(payload.get("text", ""))]
    )
    return {
        "status": "rendered",
        "path": str(output_path.resolve()),
        "width": image.width,
        "height": image.height,
        "image_count": len(prepared_images),
        "fingerprint": hashlib.sha256(fingerprint_source.encode("utf-8")).hexdigest(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Render a Knowledge Planet original post as one image.")
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        with args.input.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        print(json.dumps(render(payload, args.output), ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
