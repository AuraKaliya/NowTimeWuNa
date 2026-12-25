"""Private local page on a stock Chromium installation. No external tabs or desktop capture."""

from __future__ import annotations

from tests.apps.fixtures.browser import BrowserFixture, _BROWSER

import argparse
import ctypes
import time
from contextlib import contextmanager
from ctypes import wintypes as w
from threading import Event, Thread
from unittest.mock import patch

import win32api
import win32gui as gui


from nowtime.adapters.windows import background
from nowtime.adapters.windows import foreground as d  # noqa: E402


class GUIINFO(ctypes.Structure):
    _fields_ = [
        ("size", w.DWORD),
        ("flags", w.DWORD),
        ("active", w.HWND),
        ("focus", w.HWND),
        ("capture", w.HWND),
        ("menu", w.HWND),
        ("move", w.HWND),
        ("caret", w.HWND),
        ("bounds", w.RECT),
    ]


def _state():
    info = GUIINFO()
    info.size = ctypes.sizeof(info)
    if not ctypes.windll.user32.GetGUIThreadInfo(0, ctypes.byref(info)):
        raise RuntimeError("无法检查键盘焦点")
    return (win32api.GetLastInputInfo(), gui.GetCursorPos(), gui.GetForegroundWindow(), info.focus)


@contextmanager
def routing_probe(f):
    # Only keep booleans and counts. No window content, physical coordinates or
    # keyboard data leave this probe.
    before = _state()
    if f._owns(before[2]):
        raise AssertionError("浏览器已在前台")
    done = Event()
    observed = {
        "samples": 0,
        "focus_present": bool(before[3]),
        "input": False,
        "pointer": False,
        "foreground": False,
        "keyboard": False,
        "claimed": False,
        "interrupted": False,
    }

    def sample():
        now = _state()
        observed["samples"] += 1
        observed["focus_present"] &= bool(now[3])
        observed["input"] |= now[0] != before[0]
        observed["pointer"] |= now[1] != before[1]
        observed["foreground"] |= now[2] != before[2]
        observed["keyboard"] |= now[3] != before[3]
        observed["claimed"] |= f._owns(now[2]) or bool(now[3] and d.within(f.hwnd, now[3]))

    def probe():
        try:
            while not done.is_set():
                sample()
                done.wait(0.006)
        except Exception:
            observed["interrupted"] = True

    thread = Thread(target=probe)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()
        sample()
        print("Routing", observed, flush=True)
        assert not (observed["claimed"] or observed["interrupted"]), "浏览器激活或监测中断"
        if not observed["input"]:
            assert not (observed["pointer"] or observed["foreground"] or observed["keyboard"]), (
                "指针或焦点发生变化"
            )


def verify(browser="chrome"):
    with (
        BrowserFixture(browser) as f,
        patch.object(win32api, "SetCursorPos", side_effect=AssertionError("physical mouse")) as mouse,
        patch.object(gui, "SetForegroundWindow", side_effect=AssertionError("focus")) as activate,
        patch.object(d, "_send", side_effect=AssertionError("physical input")) as send,
    ):
        print("Launch activated:", f.launch_activated, flush=True)
        for name, role in (
            ("显示网格", 50002),
            ("展开详情", 50000),
            ("项目名称", 50004),
            ("显示标尺", 50002),
        ):
            snap = f.wait_for(name)
            ids = [i for i, n in enumerate(snap.controls, 1) if n.role == role and n.name == name]
            assert len(ids) == 1, (name, len(ids))
            action = (
                dict(type="type", id=ids[0], text="春日计划")
                if role == 50004
                else dict(type="click", id=ids[0])
            )
            with routing_probe(f):
                background.execute(snap, action)
                time.sleep(0.15)
            if role == 50002:
                assert f.checked(name)
            elif role == 50000:
                f.wait_for("详情已展开")
            else:
                f.wait_for("已填写项目名称")
            print("PASS", name, "verified", flush=True)
        for api in (mouse, activate, send):
            api.assert_not_called()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", choices=_BROWSER, default="chrome")
    verify(parser.parse_args().browser)
