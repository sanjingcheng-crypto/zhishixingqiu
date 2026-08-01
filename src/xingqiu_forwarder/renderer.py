from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .models import PostPayload
from .security import EncryptedFileVault


CANVAS_WIDTH = 1080
SIDE_MARGIN = 64
CONTENT_WIDTH = CANVAS_WIDTH - SIDE_MARGIN * 2
DEFAULT_MAX_PAGE_HEIGHT = 26000
DEFAULT_MAX_PAGES = 30
BACKGROUND = "#F4F5F7"
CARD = "#FFFFFF"
PRIMARY = "#1F2329"
SECONDARY = "#7A828E"
ACCENT = "#F5A623"
DIVIDER = "#E8EAED"


class RenderLimitError(RuntimeError):
    pass


@dataclass(frozen=True)
class RenderedPage:
    encrypted_path: Path
    width: int
    height: int
    page_index: int
    page_count: int


@dataclass
class ContentBlock:
    kind: str
    height: int
    text: str = ""
    image: Image.Image | None = None


class PostRenderer:
    def __init__(
        self,
        vault: EncryptedFileVault,
        max_page_height: int = DEFAULT_MAX_PAGE_HEIGHT,
        max_pages: int = DEFAULT_MAX_PAGES,
    ) -> None:
        if max_page_height < 900:
            raise ValueError("页面最大高度不能低于 900 像素")
        if not 1 <= max_pages <= 30:
            raise ValueError("页面数量上限必须在 1–30 之间")
        self.vault = vault
        self.max_page_height = max_page_height
        self.max_pages = max_pages
        self.font_regular = self._font(Path(r"C:\Windows\Fonts\msyh.ttc"), 30)
        self.font_bold = self._font(Path(r"C:\Windows\Fonts\msyhbd.ttc"), 34)
        self.font_author = self._font(Path(r"C:\Windows\Fonts\msyhbd.ttc"), 28)
        self.font_meta = self._font(Path(r"C:\Windows\Fonts\msyh.ttc"), 22)
        self.font_footer = self._font(Path(r"C:\Windows\Fonts\msyh.ttc"), 20)
        self.font_emoji = self._font(Path(r"C:\Windows\Fonts\seguiemj.ttf"), 30)

    @staticmethod
    def _font(path: Path, size: int) -> ImageFont.FreeTypeFont:
        if not path.exists():
            raise RuntimeError(f"缺少中文字体：{path}")
        return ImageFont.truetype(str(path), size=size)

    def render(self, payload: PostPayload, image_paths: Iterable[Path]) -> list[RenderedPage]:
        blocks = self._prepare_blocks(payload, image_paths)
        page_blocks = self._paginate(blocks)
        page_count = len(page_blocks)
        rendered: list[RenderedPage] = []
        try:
            for page_index, blocks_for_page in enumerate(page_blocks):
                page = self._draw_page(payload, blocks_for_page, page_index, page_count)
                buffer = io.BytesIO()
                page.save(buffer, format="PNG", optimize=True)
                encrypted_path = self.vault.store(
                    f"{payload.topic_id}/page-{page_index + 1:02d}.png.dpapi",
                    buffer.getvalue(),
                )
                rendered.append(
                    RenderedPage(
                        encrypted_path=encrypted_path,
                        width=page.width,
                        height=page.height,
                        page_index=page_index,
                        page_count=page_count,
                    )
                )
                page.close()
        finally:
            for block in blocks:
                if block.image is not None:
                    block.image.close()
            for blocks_for_page in page_blocks:
                for block in blocks_for_page:
                    if block.image is not None:
                        block.image.close()
        return rendered

    def _prepare_blocks(self, payload: PostPayload, image_paths: Iterable[Path]) -> list[ContentBlock]:
        scratch = Image.new("RGB", (CANVAS_WIDTH, 100), CARD)
        draw = ImageDraw.Draw(scratch)
        body = payload.text
        if payload.links:
            link_text = "\n".join(
                f"{item.get('title') or '链接'}：{item.get('url', '')}" for item in payload.links
            )
            body = f"{body}\n\n{link_text}" if body else link_text
        blocks: list[ContentBlock] = []

        def append_paragraph(paragraph: str) -> None:
            normalized = paragraph.replace("\r\n", "\n").replace("\r", "\n")
            for paragraph_line in normalized.split("\n"):
                if not paragraph_line:
                    blocks.append(ContentBlock(kind="gap", height=28))
                    continue
                for line in self._wrap_line(draw, paragraph_line):
                    blocks.append(ContentBlock(kind="text", height=48, text=line))

        for paragraph in body.replace("\r\n", "\n").split("\n"):
            append_paragraph(paragraph)
        if payload.comments:
            blocks.append(ContentBlock(kind="gap", height=34))
            append_paragraph("评论")
            blocks.append(ContentBlock(kind="gap", height=12))
            for comment in payload.comments:
                indent = "　" * min(comment.depth, 3)
                reply = f" 回复 {comment.reply_to}" if comment.reply_to else ""
                meta = " · ".join(
                    part for part in (f"{indent}{comment.author_name}{reply}", comment.published_at) if part
                )
                append_paragraph(meta)
                if comment.quote:
                    append_paragraph(f"{indent}引用：{comment.quote}")
                append_paragraph(f"{indent}{comment.text}")
                for attachment in comment.attachments:
                    name = str(attachment.get("name", "附件"))
                    kind = str(attachment.get("type", "文件"))
                    append_paragraph(f"{indent}附件：{name}（{kind}）")
                blocks.append(ContentBlock(kind="gap", height=22))
        scratch.close()

        if blocks:
            blocks.append(ContentBlock(kind="gap", height=18))
        for raw_path in image_paths:
            path = Path(raw_path).expanduser().resolve(strict=True)
            with Image.open(path) as source:
                image = ImageOps.exif_transpose(source).convert("RGB")
            if image.width != CONTENT_WIDTH:
                target_height = max(1, round(image.height * CONTENT_WIDTH / image.width))
                resized = image.resize((CONTENT_WIDTH, target_height), Image.Resampling.LANCZOS)
                image.close()
                image = resized
            blocks.append(ContentBlock(kind="image", height=image.height, image=image))
            blocks.append(ContentBlock(kind="gap", height=24))
        while blocks and blocks[-1].kind == "gap":
            blocks.pop()
        return blocks or [ContentBlock(kind="text", height=48, text="（原贴无文字内容）")]

    def _wrap_line(self, draw: ImageDraw.ImageDraw, paragraph: str) -> list[str]:
        lines: list[str] = []
        current = ""
        width = 0.0
        for character in paragraph:
            character_width = draw.textlength(character, font=self._character_font(character))
            if current and width + character_width > CONTENT_WIDTH:
                lines.append(current)
                current = character
                width = character_width
            else:
                current += character
                width += character_width
        if current:
            lines.append(current)
        return lines

    def _paginate(self, blocks: list[ContentBlock]) -> list[list[ContentBlock]]:
        header_and_footer = 70 + 176 + 34 + 78 + 48
        content_budget = self.max_page_height - header_and_footer
        if content_budget < 300:
            raise ValueError("页面内容区域过小")
        pages: list[list[ContentBlock]] = [[]]
        used = 0

        def new_page() -> None:
            nonlocal used
            pages.append([])
            used = 0
            if len(pages) > self.max_pages:
                raise RenderLimitError(f"正文和评论超过 {self.max_pages} 张图片的自动处理上限")

        for block in blocks:
            if block.kind != "image":
                if used and used + block.height > content_budget:
                    new_page()
                pages[-1].append(block)
                used += block.height
                continue

            assert block.image is not None
            image = block.image
            cursor = 0
            while cursor < image.height:
                remaining = content_budget - used
                if remaining < 240 and used:
                    new_page()
                    remaining = content_budget
                take = min(remaining, image.height - cursor)
                segment = image.crop((0, cursor, image.width, cursor + take))
                pages[-1].append(ContentBlock(kind="image", height=take, image=segment))
                used += take
                cursor += take
                if cursor < image.height:
                    new_page()
        return [page for page in pages if page]

    def _draw_page(
        self,
        payload: PostPayload,
        blocks: list[ContentBlock],
        page_index: int,
        page_count: int,
    ) -> Image.Image:
        content_height = sum(block.height for block in blocks)
        height = 70 + 176 + 34 + content_height + 78 + 48
        page = Image.new("RGB", (CANVAS_WIDTH, height), BACKGROUND)
        draw = ImageDraw.Draw(page)
        draw.rounded_rectangle((32, 32, CANVAS_WIDTH - 32, height - 32), radius=22, fill=CARD)
        y = 70
        draw.text((SIDE_MARGIN, y), payload.planet_name, font=self.font_bold, fill=PRIMARY)
        y += 58
        draw.ellipse((SIDE_MARGIN, y, SIDE_MARGIN + 54, y + 54), fill=ACCENT)
        initials = payload.owner_name.strip()[:1] or "星"
        initials_width = draw.textlength(initials, font=self.font_author)
        draw.text(
            (SIDE_MARGIN + 27 - initials_width / 2, y + 7),
            initials,
            font=self.font_author,
            fill="#FFFFFF",
        )
        draw.text((SIDE_MARGIN + 72, y - 1), payload.owner_name, font=self.font_author, fill=PRIMARY)
        draw.text((SIDE_MARGIN + 72, y + 34), payload.published_at, font=self.font_meta, fill=SECONDARY)
        y += 86
        draw.line((SIDE_MARGIN, y, CANVAS_WIDTH - SIDE_MARGIN, y), fill=DIVIDER, width=2)
        y += 34

        for block in blocks:
            if block.kind == "text":
                self._draw_mixed_line(draw, SIDE_MARGIN, y, block.text)
            elif block.kind == "image":
                assert block.image is not None
                page.paste(block.image, (SIDE_MARGIN, y))
            y += block.height

        y += 16
        draw.line((SIDE_MARGIN, y, CANVAS_WIDTH - SIDE_MARGIN, y), fill=DIVIDER, width=2)
        y += 22
        footer = "原贴正文与评论"
        if page_count > 1:
            footer += f"  ·  {page_index + 1}/{page_count}"
        draw.text((SIDE_MARGIN, y), footer, font=self.font_footer, fill=SECONDARY)
        return page

    def _character_font(self, character: str) -> ImageFont.FreeTypeFont:
        return self.font_emoji if ord(character) > 0xFFFF else self.font_regular

    def _draw_mixed_line(self, draw: ImageDraw.ImageDraw, x: int, y: int, text: str) -> None:
        for character in text:
            glyph_font = self._character_font(character)
            if glyph_font is self.font_emoji:
                draw.text((x, y), character, font=glyph_font, embedded_color=True)
            else:
                draw.text((x, y), character, font=glyph_font, fill=PRIMARY)
            x += round(draw.textlength(character, font=glyph_font))
