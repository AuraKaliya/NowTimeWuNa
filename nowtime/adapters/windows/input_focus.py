"""Observe Win32 input routing. Never attach input queues or restore focus."""

import ctypes as c
from contextlib import nullcontext
from ctypes import wintypes as w
from dataclasses import dataclass

import win32gui as gui

from nowtime.adapters.windows import foreground as d
from nowtime.adapters.windows.input_events import Visits, belongs
from nowtime.core.observation import Activity, Group, Screen, Takeover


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


def track(source, enabled, stop):
    """仅在固定窗口的自主会话中订阅输入事件。不跟随、扩展或枚举其它目标。"""
    if not enabled or source.monitor or source.follow or any(peer.follow for peer in source.peers):
        return nullcontext()
    return Visits(source, stop, current)


@dataclass(frozen=True)
class Routing:
    foreground: int
    keyboard: int
    capture: int
    known: bool = True
    menu: int = 0
    move: int = 0
    caret: int = 0

    def owners(self):
        """观察、提交和回读使用相同的输入归属，不跟踪按键内容。"""
        return ((self.foreground, "前台"), (self.keyboard, "键盘焦点"), (self.capture, "鼠标捕获"),
                (self.menu, "菜单"), (self.move, "窗口移动"), (self.caret, "插入符"))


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
        return Routing(active, info.focus or 0, info.capture or 0,
                       menu=info.menu or 0, move=info.move or 0, caret=info.caret or 0)
    return Routing(gui.GetForegroundWindow(), 0, 0, False)


def activity(snapshot, previous=None):
    """只投影到获准的窗口和当帧控件，不收集其它窗口标题或用户输入内容。"""
    if isinstance(snapshot, Group):
        windows = snapshot.clients
    elif isinstance(snapshot, Screen):
        windows = tuple(r.client for r in snapshot.regions)
    else:
        windows = (snapshot,)
    try:
        state = current()
        if not state.known or not state.foreground:
            return Activity(False, entered=previous.entered if previous else ())
        touched, controls = [], []
        earlier = dict(previous.entered) if previous else {}
        occupied = {h for h, _ in previous.occupied} if previous else set()
        last = {}
        for window in windows:
            if window is None:
                continue
            hwnd = window.hwnd
            if hwnd in earlier:
                last[hwnd] = earlier[hwnd]
            root = d.foreground_root(hwnd)
            signals = [
                label for handle, label in state.owners()
                if belongs(root, handle)
            ]
            if signals:
                touched.append((hwnd, "、".join(signals)))
                if hwnd not in occupied:
                    last[hwnd] = snapshot.created
        affected = {h for h, _ in touched}
        if affected:
            for i in range(len(snapshot.controls)):
                slot = snapshot.owners[i][0] if isinstance(snapshot, (Group, Screen)) else 0
                if windows[slot] and windows[slot].hwnd in affected:
                    controls.append(i + 1)
        return Activity(True, tuple(touched), tuple(controls), tuple(last.items()))
    except (gui.error, OSError, d.DesktopError):
        return Activity(False, entered=previous.entered if previous else ())


def require_background(root):
    """返回已核对的路由快照，后续比较不再以抢焦点后的样本为基准。"""
    state = current()
    if not state.known:
        raise Takeover("输入焦点尚未稳定，已暂停本步。")
    if not state.foreground or any(
        belongs(root, handle)
        for handle, _ in state.owners()
    ):
        raise Takeover("请先切到其他窗口，再继续后台操作。")
    return state


def verify(before, after, root):
    """仅检查目标引起的路由变化，不抢回其它窗口的输入。"""
    if not before.known or not after.known:
        raise Takeover("暂时无法核实输入焦点，请检查本步结果。")
    if before.foreground != after.foreground and belongs(root, after.foreground):
        raise Takeover("目标应用自行切到前台，已暂停，请检查结果。")
    if before.keyboard != after.keyboard and belongs(root, after.keyboard):
        raise Takeover("目标应用切换了键盘焦点，已暂停，请检查结果。")
    if before.capture != after.capture and belongs(root, after.capture):
        raise Takeover("目标应用捕获了鼠标，已暂停，请检查结果。")
    for (old, _), (new, label) in zip(before.owners()[3:], after.owners()[3:]):
        if old != new and belongs(root, new):
            raise Takeover(f"目标应用改变了{label}归属，已暂停，请检查结果。")
