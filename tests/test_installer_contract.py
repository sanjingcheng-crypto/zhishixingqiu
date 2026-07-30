from __future__ import annotations

from pathlib import Path


SCRIPT = (
    Path(__file__).resolve().parents[1] / "installer" / "xingqiu-forwarder.iss"
).read_text(encoding="utf-8")


def test_installer_detects_and_cooperatively_closes_running_app() -> None:
    assert "AppMutex={#MyAppMutex}" in SCRIPT
    assert "CurUninstallStep = usAppMutexCheck" in SCRIPT
    assert "CheckForMutexes('{#MyAppMutex}')" in SCRIPT
    assert "shutdown --event-name" in SCRIPT
    assert "检测到星球转发助手仍在运行" in SCRIPT


def test_uninstaller_cleans_credentials_before_deleting_program_files() -> None:
    pre_cleanup = SCRIPT.index("if CurUninstallStep = usUninstall then")
    post_cleanup = SCRIPT.index("CurUninstallStep = usPostUninstall")

    assert pre_cleanup < post_cleanup
    assert "uninstall-cleanup" in SCRIPT[pre_cleanup:post_cleanup]
    assert "--clear-credentials" in SCRIPT[pre_cleanup:post_cleanup]
    assert "知识星球系统凭据" in SCRIPT[pre_cleanup:post_cleanup]


def test_delete_data_option_covers_app_data_and_external_group_config() -> None:
    assert "{localappdata}\\{#MyDataDirName}" in SCRIPT
    assert "{userdocs}\\{#MyConfigDirName}" in SCRIPT
    assert "HasUninstallParameter('/CLEARDATA')" in SCRIPT


def test_installer_can_be_isolated_for_real_lifecycle_testing() -> None:
    for define in (
        "MyAppName",
        "MyAppId",
        "MyAppMutex",
        "MyShutdownEvent",
        "MyDataDirName",
        "MyConfigDirName",
    ):
        assert f"#ifndef {define}" in SCRIPT
