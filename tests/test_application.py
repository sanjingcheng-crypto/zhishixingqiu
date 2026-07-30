from __future__ import annotations

import pytest

from xingqiu_forwarder.ui.application import _exit_application


class _CallRecorder:
    def __init__(self, calls: list[str], name: str, *, error: Exception | None = None) -> None:
        self.calls = calls
        self.name = name
        self.error = error

    def hide(self) -> None:
        self.calls.append(f"hide:{self.name}")

    def stop(self) -> None:
        self.calls.append(f"stop:{self.name}")
        if self.error is not None:
            raise self.error

    def shutdown_background_tasks(self) -> None:
        self.calls.append(f"shutdown:{self.name}")

    def quit(self) -> None:
        self.calls.append(f"quit:{self.name}")


def test_exit_hides_all_ui_before_stopping_background_monitor() -> None:
    calls: list[str] = []

    _exit_application(
        _CallRecorder(calls, "app"),
        _CallRecorder(calls, "window"),
        _CallRecorder(calls, "tray"),
        _CallRecorder(calls, "overlay"),
        _CallRecorder(calls, "controller"),
    )

    assert calls == [
        "hide:tray",
        "hide:overlay",
        "hide:window",
        "shutdown:window",
        "stop:controller",
        "quit:app",
    ]


def test_exit_still_quits_if_background_cleanup_fails() -> None:
    calls: list[str] = []

    with pytest.raises(RuntimeError, match="cleanup failed"):
        _exit_application(
            _CallRecorder(calls, "app"),
            _CallRecorder(calls, "window"),
            _CallRecorder(calls, "tray"),
            _CallRecorder(calls, "overlay"),
            _CallRecorder(calls, "controller", error=RuntimeError("cleanup failed")),
        )

    assert calls[-1] == "quit:app"
