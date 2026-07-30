from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def create_test_card(destination: Path, planet_name: str = "尚未配置") -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (900, 540), "#F4F5F7")
    draw = ImageDraw.Draw(image)
    title_font = ImageFont.truetype(r"C:\Windows\Fonts\msyhbd.ttc", 48)
    body_font = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 28)
    meta_font = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 22)
    draw.rounded_rectangle((36, 36, 864, 504), radius=28, fill="white")
    draw.ellipse((76, 78, 144, 146), fill="#F5A623")
    draw.text((93, 86), "星", font=body_font, fill="white")
    draw.text((168, 76), "星球转发助手", font=title_font, fill="#1F2329")
    draw.text((76, 194), "测试消息，不是知识星球新帖", font=title_font, fill="#20A464")
    draw.text((76, 280), f"目标星球：{planet_name}", font=body_font, fill="#4A525D")
    draw.text((76, 334), "仅发送到“文件传输助手”，不会发送到微信群。", font=body_font, fill="#4A525D")
    draw.text(
        (76, 430),
        datetime.now().astimezone().strftime("测试时间：%Y-%m-%d %H:%M:%S"),
        font=meta_font,
        fill="#7A828E",
    )
    temporary = destination.with_suffix(destination.suffix + ".part")
    image.save(temporary, format="PNG", optimize=True)
    image.close()
    temporary.replace(destination)
    return destination.resolve()
