from __future__ import annotations

from PIL import Image

from xingqiu_forwarder.test_card import create_test_card


def test_test_card_is_a_png(tmp_path) -> None:
    path = create_test_card(tmp_path / "card.png")
    with Image.open(path) as image:
        assert image.format == "PNG"
        assert image.size == (900, 540)
