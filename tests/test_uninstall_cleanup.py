from __future__ import annotations

from xingqiu_forwarder import uninstall_cleanup


def test_uninstall_cleanup_removes_tasks_and_credentials(monkeypatch) -> None:
    calls: list[str] = []

    class Scheduler:
        def remove(self) -> None:
            calls.append("tasks")

    class Cli:
        def logout(self) -> None:
            calls.append("credentials")

    monkeypatch.setattr(uninstall_cleanup, "WindowsTaskScheduler", Scheduler)
    monkeypatch.setattr(uninstall_cleanup, "ZsxqCli", Cli)

    assert uninstall_cleanup.prepare_uninstall(clear_credentials=True) == []
    assert calls == ["tasks", "credentials"]


def test_uninstall_cleanup_keeps_credentials_when_user_keeps_data(monkeypatch) -> None:
    calls: list[str] = []

    class Scheduler:
        def remove(self) -> None:
            calls.append("tasks")

    class Cli:
        def logout(self) -> None:
            calls.append("credentials")

    monkeypatch.setattr(uninstall_cleanup, "WindowsTaskScheduler", Scheduler)
    monkeypatch.setattr(uninstall_cleanup, "ZsxqCli", Cli)

    assert uninstall_cleanup.prepare_uninstall(clear_credentials=False) == []
    assert calls == ["tasks"]


def test_uninstall_cleanup_reports_credential_failure(monkeypatch) -> None:
    class Scheduler:
        @staticmethod
        def remove() -> None:
            return None

    class Cli:
        @staticmethod
        def logout() -> None:
            raise RuntimeError("keychain unavailable")

    monkeypatch.setattr(uninstall_cleanup, "WindowsTaskScheduler", Scheduler)
    monkeypatch.setattr(uninstall_cleanup, "ZsxqCli", Cli)

    errors = uninstall_cleanup.prepare_uninstall(clear_credentials=True)

    assert len(errors) == 1
    assert "系统凭据清理失败" in errors[0]
