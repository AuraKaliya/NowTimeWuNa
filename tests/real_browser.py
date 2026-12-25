"""Private local page on a stock Chromium installation. No external tabs or desktop capture."""

from __future__ import annotations

import argparse
import ctypes
import os
import secrets
import sys
import time
from contextlib import ExitStack, contextmanager
from ctypes import wintypes as w
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

import win32api
import win32con as wc
import win32gui as gui
import win32process

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from nowtime import background, watch  # noqa: E402
from nowtime import desktop as d  # noqa: E402

_BROWSER = {
    "chrome": Path(os.environ["ProgramFiles"]) / "Google/Chrome/Application/chrome.exe",
    "edge": Path(os.environ["ProgramFiles(x86)"]) / "Microsoft/Edge/Application/msedge.exe",
}
_HTML = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline';script-src 'unsafe-inline';frame-src 'self';form-action 'none';base-uri 'none'">
<title>NowTime 浏览器验证 TITLE_ID</title>
<style>
body{font:17px "Microsoft YaHei UI";background:#f6f7fd;color:#202944;padding:18px 28px}
main{max-width:600px;margin:auto}
h1{font-size:23px;margin:0 0 12px}
section{padding:18px;background:#fff;border-radius:16px;display:grid;gap:14px}
label{display:flex;align-items:center;gap:7px}
input[type=checkbox]{height:20px;width:20px}
input[type=text]{border:1px solid #ccc;border-radius:7px;height:34px;font:inherit}
button{background:#4656c6;color:#fff;border:0;padding:8px 18px;font:inherit;border-radius:8px}
iframe{border:none;height:52px}
</style>
<main><h1>项目预览选项</h1>
<section>
<label><input type="checkbox">显示网格</label>
<label><input type="checkbox">显示行号</label>
<label>项目名称<input type="text" autocomplete="off" oninput="document.getElementById('reply').textContent=this.value==='春日计划'?'已填写项目名称':''"></label>
<div><button onclick="document.getElementById('details').textContent='详情已展开'">展开详情</button></div>
<div id="details">详情已折叠</div><div id="reply"></div>
<iframe title="附加选项" srcdoc="<label><input type='checkbox'>显示标尺</label>"></iframe>
</section></main></html>"""


@contextmanager
def _reference_window():
    """Provide an independent focus target on a test desktop with no other apps."""
    ready, stop = Event(), Event()

    def run():
        hwnd = gui.CreateWindow(
            "STATIC",
            "NowTime · 后台验证参照",
            wc.WS_OVERLAPPEDWINDOW,
            35,
            70,
            320,
            100,
            0,
            0,
            win32api.GetModuleHandle(None),
            None,
        )
        try:
            gui.ShowWindow(hwnd, wc.SW_SHOWNORMAL)
            ready.set()
            while not stop.wait(0.02) and gui.IsWindow(hwnd):
                gui.PumpWaitingMessages()
        finally:
            if gui.IsWindow(hwnd):
                gui.DestroyWindow(hwnd)

    thread = Thread(target=run, daemon=True)
    thread.start()
    try:
        if not ready.wait(3):
            raise RuntimeError("未能创建测试参照窗口")
        yield
    finally:
        stop.set()
        thread.join(3)
        if thread.is_alive():
            raise RuntimeError("测试参照窗口尚未退出")


class BrowserFixture:
    def __init__(self, browser="chrome"):
        self.browser = browser
        self.token = secrets.token_hex(8)
        self.launch_activated = False
        self.fixtures = ExitStack()

    def _owns(self, h):
        return h and gui.IsWindow(h) and win32process.GetWindowThreadProcessId(h)[1] == self.pid

    def __enter__(self):
        from nowtime.web_session import Browser

        self.host = Browser(
            "msedge" if self.browser == "edge" else "chrome",
            fixture_html=_HTML.replace("TITLE_ID", self.token),
        ).start()
        self.fixtures.callback(self.host.close)
        try:
            if not self.host.ready.wait(32) or self.host.error:
                raise RuntimeError(self.host.error or "Timeout")
            self.hwnd, self.pid = self.host.hwnd, self.host.pid
            self.launch_activated = self.host.launched_active
            assert self._owns(self.hwnd)
            previous = None
            for _ in range(28):
                time.sleep(0.18)
                current = d._target(self.hwnd)
                if current == previous and current[0] == self.pid and self.token in current[1]:
                    self.title = current[1]
                    break
                previous = current
            else:
                raise RuntimeError("测试页标题尚未稳定")
            self.source = watch.Source(self.hwnd, self.title, self.pid, False)
            if self.hwnd == gui.GetForegroundWindow():
                # Cold launch only. Never change focus to recover from a failed action.
                self.launch_activated = True
                self.fixtures.enter_context(_reference_window())
            self.wait_for("显示网格")
            # Separate cold Chromium startup from the measured dispatch period.
            # UIA initialization and the first paint can both activate the window.
            deadline = time.monotonic() + 7
            stable = time.monotonic()
            while time.monotonic() < deadline:
                if self._owns(gui.GetForegroundWindow()):
                    assert self._owns(self.hwnd) and self.token in gui.GetWindowText(self.hwnd)
                    self.launch_activated = True
                    gui.ShowWindow(self.hwnd, wc.SW_HIDE)
                    time.sleep(0.25)
                    gui.ShowWindow(self.hwnd, wc.SW_SHOWNOACTIVATE)
                    gui.SetWindowPos(
                        self.hwnd,
                        wc.HWND_BOTTOM,
                        0,
                        0,
                        0,
                        0,
                        wc.SWP_NOSIZE | wc.SWP_NOMOVE | wc.SWP_NOACTIVATE,
                    )
                    stable = time.monotonic()
                elif time.monotonic() - stable >= 1.2:
                    break
                time.sleep(0.04)
            else:
                raise RuntimeError("浏览器未在后台稳定，未执行任何步骤。")
            self.wait_for("显示网格")
            return self
        except BaseException:
            self.fixtures.close()
            raise

    def __exit__(self, *_):
        self.fixtures.close()
        if self.host.thread.is_alive():
            raise RuntimeError("测试浏览器尚未退出")

    def observe(self):
        if not self._owns(self.hwnd) or self.token not in gui.GetWindowText(self.hwnd):
            raise RuntimeError("测试页来源已变化")
        snap = d.observe(self.hwnd)
        if (snap.pid, snap.title) != (self.pid, self.title):
            raise RuntimeError("测试页已切换")
        return snap

    def wait_for(self, name, timeout=5):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            snap = self.observe()
            if any(n.name == name for n in snap.controls):
                return snap
            time.sleep(0.1)
        raise AssertionError(f"未获取测试控件 {name}，共有 {len(snap.controls)} 个控件")

    def checked(self, name):
        snap = self.observe()
        return any(n.name == name and n.checked is True for n in snap.controls)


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
