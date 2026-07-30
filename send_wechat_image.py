from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path


PYWEIXIN_SCRIPTS = Path(r"C:\Users\Administrator\.codex\skills\pyweixin-rpa\scripts")
sys.path.insert(0, str(PYWEIXIN_SCRIPTS))

from pyweixin import Navigator, SystemSettings, Tools  # noqa: E402
from pyweixin.Uielements import Buttons, Edits, Texts  # noqa: E402


def send_image(image_path: Path, target: str) -> dict:
    resolved = image_path.resolve(strict=True)
    if resolved.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise ValueError(f"Unsupported image type: {resolved.suffix}")

    window = Navigator.open_dialog_window(
        friend=target,
        is_maximize=True,
        search_pages=0,
    )
    current_name = window.child_window(**Texts.CurrentChatNameText).window_text()
    if current_name != target:
        raise RuntimeError(f"Target validation failed: expected {target!r}, got {current_name!r}")
    if not Tools.is_group_chat(window):
        raise RuntimeError(f"Target is not a group chat: {target!r}")

    edit = window.child_window(**Edits.CurrentChatEdit)
    edit.click_input()
    edit.type_keys("^a{BACKSPACE}")
    SystemSettings.copy_files_to_clipboard([str(resolved)])
    edit.click_input()
    edit.type_keys("^v")
    time.sleep(1.0)

    send_button = window.child_window(**Buttons.SendButton)
    if not send_button.exists(timeout=2):
        raise RuntimeError("WeChat send button was not found after pasting the image")
    send_button.click_input()
    return {"status": "sent", "target": target, "image": str(resolved)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Send one image to an exact WeChat group.")
    parser.add_argument("image", type=Path)
    parser.add_argument("--target", default="我爱我家")
    args = parser.parse_args()
    try:
        print(json.dumps(send_image(args.image, args.target), ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
