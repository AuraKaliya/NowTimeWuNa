"""Observe Win32 input routing. Never attach input queues or restore focus."""

import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass

import win32gui as gui

from nowtime.adapters.windows import foreground as d


class _Gui(c.Structure):
    _fields_ = [
        ("size", w.DWORD),
        ("flags", w.DWORD),
        ("active", w.HWND),
        ("focus", w.HWND),
        ("capture", w.HWND),
        ("menu", w.HWND),
        ("move", w.HWND),
        ("caret", w.HWND),
        ("area", w.RECT),
    ]


_info = d._user.GetGUIThreadInfo
_info.argtypes = (w.DWORD, c.POINTER(_Gui))
_info.restype = w.BOOL


@dataclass(frozen=True)
class Routing:
    foreground: int
    keyboard: int
    capture: int


def current():
    """Retrieve only window identifiers. An unstable foreground has no trustworthy focus."""
    info = _Gui()
    info.size = c.sizeof(info)
    active = gui.GetForegroundWindow()
    if (
        active
        and _info(0, c.byref(info))
        and info.active == active
        and gui.GetForegroundWindow() == active
    ):
        return Routing(active, info.focus or 0, info.capture or 0)
    return Routing(gui.GetForegroundWindow(), 0, 0)


def require_background(root):
    state = current()
    if not state.foreground or any(
        handle and d.within(root, handle)
        for handle in (state.foreground, state.keyboard, state.capture)
    ):
        raise d.DesktopError("请先切到其他窗口，再继续后台操作。")


def verify(before, after, root):
    if before.foreground != after.foreground and after.foreground == root:
        raise d.DesktopError("目标应用自行切到前台，已暂停，请检查结果。")
    if before.keyboard != after.keyboard and after.keyboard and d.within(root, after.keyboard):
        raise d.DesktopError("目标应用切换了键盘焦点，已暂停，请检查结果。")
    if before.capture != after.capture and after.capture and d.within(root, after.capture):
        raise d.DesktopError("目标应用捕获了鼠标，已暂停，请检查结果。")
