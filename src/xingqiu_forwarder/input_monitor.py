from __future__ import annotations

import ctypes
import os
import threading
from ctypes import wintypes


WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_QUIT = 0x0012
HC_ACTION = 0
LLMHF_INJECTED = 0x00000001
LLKHF_INJECTED = 0x00000010


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class PhysicalInputMonitor:
    """Track physical keyboard/mouse input while ignoring injected automation input."""

    def __init__(self) -> None:
        if os.name != "nt":
            raise RuntimeError("物理键鼠监控仅支持 Windows")
        self._generation = 0
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._started = threading.Event()
        self._error: BaseException | None = None
        self._mouse_hook = None
        self._keyboard_hook = None
        self._mouse_callback = None
        self._keyboard_callback = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._started.clear()
        self._error = None
        self._thread = threading.Thread(target=self._message_loop, name="physical-input-monitor", daemon=True)
        self._thread.start()
        if not self._started.wait(timeout=5):
            raise RuntimeError("物理键鼠监控启动超时")
        if self._error:
            raise RuntimeError("物理键鼠监控启动失败") from self._error

    def stop(self) -> None:
        if not self._thread or not self._thread.is_alive():
            return
        ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self._thread.join(timeout=5)
        self._thread = None

    def token(self) -> int:
        with self._lock:
            return self._generation

    def changed_since(self, token: int) -> bool:
        with self._lock:
            return self._generation != token

    def _record(self) -> None:
        with self._lock:
            self._generation += 1

    def _message_loop(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t,
            ctypes.c_int,
            wintypes.WPARAM,
            wintypes.LPARAM,
        )
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = ctypes.c_void_p
        user32.SetWindowsHookExW.argtypes = [
            ctypes.c_int,
            callback_type,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        user32.SetWindowsHookExW.restype = ctypes.c_void_p
        user32.CallNextHookEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        user32.UnhookWindowsHookEx.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.GetMessageW.restype = wintypes.BOOL

        def mouse_callback(code, wparam, lparam):
            if code == HC_ACTION:
                data = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if not data.flags & LLMHF_INJECTED:
                    self._record()
            return user32.CallNextHookEx(self._mouse_hook, code, wparam, lparam)

        def keyboard_callback(code, wparam, lparam):
            if code == HC_ACTION:
                data = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if not data.flags & LLKHF_INJECTED:
                    self._record()
            return user32.CallNextHookEx(self._keyboard_hook, code, wparam, lparam)

        self._mouse_callback = callback_type(mouse_callback)
        self._keyboard_callback = callback_type(keyboard_callback)
        try:
            self._thread_id = kernel32.GetCurrentThreadId()
            module = kernel32.GetModuleHandleW(None)
            self._mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_callback, module, 0)
            self._keyboard_hook = user32.SetWindowsHookExW(
                WH_KEYBOARD_LL, self._keyboard_callback, module, 0
            )
            if not self._mouse_hook or not self._keyboard_hook:
                raise ctypes.WinError()
            self._started.set()
            message = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        except BaseException as error:
            self._error = error
            self._started.set()
        finally:
            if self._mouse_hook:
                user32.UnhookWindowsHookEx(self._mouse_hook)
            if self._keyboard_hook:
                user32.UnhookWindowsHookEx(self._keyboard_hook)
            self._mouse_hook = None
            self._keyboard_hook = None
