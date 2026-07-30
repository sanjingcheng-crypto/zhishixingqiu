from __future__ import annotations

import os

import win32api
import win32con
import win32event


INSTANCE_MUTEX_NAME = r"Local\XingqiuForwarderDesktop"
SHUTDOWN_EVENT_NAME = r"Local\XingqiuForwarderShutdown"


def instance_mutex_name() -> str:
    return os.environ.get("XINGQIU_FORWARDER_INSTANCE_MUTEX", INSTANCE_MUTEX_NAME)


def shutdown_event_name() -> str:
    return os.environ.get("XINGQIU_FORWARDER_SHUTDOWN_EVENT", SHUTDOWN_EVENT_NAME)


def request_running_instance_exit(event_name: str | None = None) -> bool:
    """Signal the running desktop instance without terminating it forcefully."""
    event_name = event_name or shutdown_event_name()
    try:
        event = win32event.OpenEvent(win32con.EVENT_MODIFY_STATE, False, event_name)
    except Exception as error:
        if getattr(error, "winerror", None) == 2:
            return False
        raise
    try:
        win32event.SetEvent(event)
        return True
    finally:
        win32api.CloseHandle(event)


def shutdown_requested(event) -> bool:
    return win32event.WaitForSingleObject(event, 0) == win32event.WAIT_OBJECT_0
