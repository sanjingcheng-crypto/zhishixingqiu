from __future__ import annotations

from pathlib import Path

import pytest

from xingqiu_forwarder.target_group_config import (
    DEFAULT_TARGET_GROUPS_FOLDER_NAME,
    TARGET_GROUPS_FILENAME,
    TargetGroupConfigError,
    default_target_group_folder,
    parse_target_groups,
    read_target_group_file,
    read_target_group_folder,
    write_target_group_folder,
)


def test_default_target_group_folder_uses_documents_subfolder(tmp_path: Path) -> None:
    assert default_target_group_folder(tmp_path) == (
        tmp_path / "Documents" / DEFAULT_TARGET_GROUPS_FOLDER_NAME
    )


def test_default_target_group_folder_supports_isolated_override(
    tmp_path: Path, monkeypatch
) -> None:
    isolated = tmp_path / "isolated-config"
    monkeypatch.setenv("XINGQIU_FORWARDER_TARGET_GROUP_CONFIG_DIR", str(isolated))

    assert default_target_group_folder() == isolated.resolve()


def test_target_group_folder_is_human_editable_and_ordered(tmp_path: Path) -> None:
    destination = write_target_group_folder(tmp_path, ["群一", "群二"])

    assert destination.name == TARGET_GROUPS_FILENAME
    assert destination.read_text(encoding="utf-8").endswith("群一\n群二\n")
    assert read_target_group_file(destination) == ["群一", "群二"]
    assert read_target_group_folder(tmp_path) == ["群一", "群二"]


def test_empty_group_list_still_creates_editable_default_file(tmp_path: Path) -> None:
    destination = write_target_group_folder(tmp_path, [])

    assert destination.is_file()
    assert "每行填写一个完整群名" in destination.read_text(encoding="utf-8")
    with pytest.raises(TargetGroupConfigError, match="没有可导入"):
        read_target_group_folder(tmp_path)


def test_target_group_parser_allows_comments_blank_lines_and_hash_names() -> None:
    text = "\ufeff# 说明\n\n群一\n#特殊群\n"

    assert parse_target_groups(text) == ["群一", "#特殊群"]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("群一\n群一\n", "重复"),
        ("\n# 只有说明\n", "没有可导入"),
        ("\n".join(f"群{index}" for index in range(11)), "最多"),
    ],
)
def test_target_group_parser_rejects_unsafe_files(text: str, message: str) -> None:
    with pytest.raises(TargetGroupConfigError, match=message):
        parse_target_groups(text)


def test_missing_target_group_file_has_actionable_error(tmp_path: Path) -> None:
    with pytest.raises(TargetGroupConfigError, match=TARGET_GROUPS_FILENAME):
        read_target_group_folder(tmp_path)
