from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from xingqiu_forwarder.models import PostComment, PostPayload
from xingqiu_forwarder.renderer import PostRenderer, RenderLimitError
from xingqiu_forwarder.security import EncryptedFileVault, PlaintextProtector


def payload(text: str) -> PostPayload:
    return PostPayload(
        topic_id="render-topic",
        planet_id="planet",
        planet_name="测试星球",
        owner_id="owner",
        owner_name="星主",
        published_at="2026-07-29 12:00",
        text=text,
    )


def vault(tmp_path: Path) -> EncryptedFileVault:
    return EncryptedFileVault(tmp_path / "records", tmp_path / "temp", PlaintextProtector())


def test_renderer_splits_long_post_and_encrypts_pages(tmp_path: Path) -> None:
    encrypted_vault = vault(tmp_path)
    renderer = PostRenderer(encrypted_vault, max_page_height=1200, max_pages=9)

    pages = renderer.render(payload("这是一段测试内容。" * 90), [])

    assert 2 <= len(pages) <= 9
    assert all(page.page_count == len(pages) for page in pages)
    for page in pages:
        raw = page.encrypted_path.read_bytes()
        assert raw.startswith(b"TEST:")
        with Image.open(io.BytesIO(encrypted_vault.read(page.encrypted_path))) as image:
            assert image.width == 1080
            assert image.height <= 1200


def test_renderer_splits_tall_original_image(tmp_path: Path) -> None:
    source = tmp_path / "source.png"
    Image.new("RGB", (952, 1500), "#336699").save(source)
    encrypted_vault = vault(tmp_path)
    renderer = PostRenderer(encrypted_vault, max_page_height=1200, max_pages=9)

    pages = renderer.render(payload("带原图的帖子"), [source])

    assert len(pages) >= 2
    assert all(page.height <= 1200 for page in pages)


def test_renderer_refuses_more_than_configured_page_limit(tmp_path: Path) -> None:
    renderer = PostRenderer(vault(tmp_path), max_page_height=900, max_pages=1)

    with pytest.raises(RenderLimitError, match="1 张"):
        renderer.render(payload("超长正文" * 200), [])


def test_renderer_handles_multiline_comment_text(tmp_path: Path) -> None:
    post = payload("正文")
    post = PostPayload(
        **{
            **post.to_dict(),
            "comments": [
                PostComment(
                    comment_id="comment-1",
                    author_name="评论者",
                    published_at="2026-07-31 21:00",
                    text="第一行\n第二行\r\n第三行",
                )
            ],
        }
    )

    pages = PostRenderer(vault(tmp_path)).render(post, [])

    assert pages
