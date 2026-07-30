from __future__ import annotations

from uuid import uuid4

import win32api
import win32event

from xingqiu_forwarder.desktop_instance import (
    instance_mutex_name,
    request_running_instance_exit,
    shutdown_event_name,
    shutdown_requested,
)


def test_shutdown_signal_reaches_running_instance_event() -> None:
    event_name = rf"Local\XingqiuForwarderShutdown-Test-{uuid4()}"
    event = win32event.CreateEvent(None, True, False, event_name)
    try:
        assert request_running_instance_exit(event_name)
        assert shutdown_requested(event)
    finally:
        win32api.CloseHandle(event)


def test_shutdown_signal_reports_when_no_instance_exists() -> None:
    event_name = rf"Local\XingqiuForwarderShutdown-Missing-{uuid4()}"

    assert not request_running_instance_exit(event_name)


def test_instance_object_names_can_be_isolated_for_lifecycle_tests(monkeypatch) -> None:
    monkeypatch.setenv("XINGQIU_FORWARDER_INSTANCE_MUTEX", r"Local\LifecycleMutex")
    monkeypatch.setenv("XINGQIU_FORWARDER_SHUTDOWN_EVENT", r"Local\LifecycleShutdown")

    assert instance_mutex_name() == r"Local\LifecycleMutex"
    assert shutdown_event_name() == r"Local\LifecycleShutdown"
