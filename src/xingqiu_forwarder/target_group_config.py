from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable


TARGET_GROUPS_FILENAME = "目标微信群.txt"
DEFAULT_TARGET_GROUPS_FOLDER_NAME = "星球转发助手群配置"
MAX_TARGET_GROUPS = 10

_HEADER = """# 星球转发助手目标微信群
# 每行填写一个完整群名；行顺序就是发送顺序。
# 可以添加空行；以“# ”开头的行是说明，不会被导入。
# 修改后，请在应用的“微信群”页面重新选择此配置文件导入。

"""


class TargetGroupConfigError(ValueError):
    pass


def parse_target_groups(text: str) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for line_number, raw_line in enumerate(text.removeprefix("\ufeff").splitlines(), start=1):
        name = raw_line.strip()
        if not name or name.startswith("# "):
            continue
        if len(name) > 200:
            raise TargetGroupConfigError(f"第 {line_number} 行群名超过 200 个字符")
        if name in seen:
            raise TargetGroupConfigError(f"第 {line_number} 行重复了群名“{name}”")
        seen.add(name)
        names.append(name)
    if not names:
        raise TargetGroupConfigError("配置文件中没有可导入的群名")
    if len(names) > MAX_TARGET_GROUPS:
        raise TargetGroupConfigError(f"最多只能导入 {MAX_TARGET_GROUPS} 个目标群，当前有 {len(names)} 个")
    return names


def render_target_groups(names: Iterable[str]) -> str:
    source = [str(name) for name in names]
    if not source:
        return _HEADER
    normalized = parse_target_groups("\n".join(source))
    return _HEADER + "\n".join(normalized) + "\n"


def default_target_group_folder(home: Path | None = None) -> Path:
    override = os.environ.get("XINGQIU_FORWARDER_TARGET_GROUP_CONFIG_DIR")
    if home is None and override:
        return Path(override).expanduser().resolve()
    user_home = Path(home) if home is not None else Path.home()
    return user_home / "Documents" / DEFAULT_TARGET_GROUPS_FOLDER_NAME


def read_target_group_file(path: Path) -> list[str]:
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise TargetGroupConfigError(f"所选配置文件不存在：{path.name}")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise TargetGroupConfigError("配置文件不是 UTF-8 编码，请用记事本另存为 UTF-8") from error
    return parse_target_groups(text)


def read_target_group_folder(folder: Path) -> list[str]:
    return read_target_group_file(Path(folder) / TARGET_GROUPS_FILENAME)


def write_target_group_folder(folder: Path, names: Iterable[str]) -> Path:
    directory = Path(folder).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / TARGET_GROUPS_FILENAME
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    temporary.write_text(render_target_groups(names), encoding="utf-8", newline="\n")
    os.replace(temporary, destination)
    return destination
