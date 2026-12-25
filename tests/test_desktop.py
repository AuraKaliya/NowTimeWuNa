"""Tests run offline. Set NOWTIME_GUI_TEST=1 to operate a disposable test window."""

import base64
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import win32api
import win32con as wc
import win32gui as gui
import win32process


def _fixture():
    # Standalone native app. Its only side effect is recording the last event
    # in its own static label, so clicks and keystrokes can be verified.
    def proc(hwnd, msg, wp, lp):
        if msg == wc.WM_CLOSE:
            gui.DestroyWindow(hwnd)
            return 0
        if msg == wc.WM_DESTROY:
            gui.PostQuitMessage(0)
            return 0
        if msg == wc.WM_COMMAND and wp == 101:
            gui.SetWindowText(label, "clicked")
        elif msg == wc.WM_COMMAND and wp in (106, 107):
            selected = [
                name
                for ident, name in ((106, "自动换行"), (107, "显示行号"))
                if gui.SendMessage(gui.GetDlgItem(hwnd, ident), wc.BM_GETCHECK, 0, 0)
            ]
            gui.SetWindowText(label, "、".join(selected) or "等待操作")
        elif msg == wc.WM_MOUSEMOVE and wp & wc.MK_LBUTTON:
            gui.SetWindowText(label, "dragged")
        elif msg == wc.WM_MOUSEWHEEL:
            gui.SetWindowText(label, "wheel")
        return gui.DefWindowProc(hwnd, msg, wp, lp)

    klass = gui.WNDCLASS()
    klass.lpszClassName = "NowTimeUiTest"
    klass.lpfnWndProc = proc
    klass.hInstance = win32api.GetModuleHandle(None)
    klass.hbrBackground = wc.COLOR_WINDOW + 1
    gui.RegisterClass(klass)
    hwnd = gui.CreateWindow(
        klass.lpszClassName,
        "NowTime · 操作验证",
        wc.WS_OVERLAPPEDWINDOW,
        180,
        135,
        520,
        380,
        0,
        0,
        klass.hInstance,
        None,
    )

    def child(kind, text, x, y, ident, flags=0):
        return gui.CreateWindow(
            kind,
            text,
            wc.WS_CHILD | wc.WS_VISIBLE | flags,
            x,
            y,
            210,
            40,
            hwnd,
            ident,
            klass.hInstance,
            None,
        )

    child("BUTTON", "测试按钮", 10, 10, 101)
    label = child("STATIC", "等待操作", 235, 10, 102)
    child("EDIT", "", 10, 65, 103, wc.WS_BORDER | wc.ES_AUTOHSCROLL)
    child("BUTTON", "删除", 235, 65, 104)
    child("BUTTON", "自动换行", 235, 120, 106, wc.BS_AUTOCHECKBOX)
    child("BUTTON", "显示行号", 235, 165, 107, wc.BS_AUTOCHECKBOX)
    if "--password" in sys.argv:
        child("EDIT", "test-mask-value", 10, 120, 105, wc.WS_BORDER | wc.ES_PASSWORD)
    gui.ShowWindow(hwnd, wc.SW_SHOWNOACTIVATE if "--no-activate" in sys.argv else wc.SW_SHOWNORMAL)
    gui.UpdateWindow(hwnd)
    print(hwnd, os.getpid(), flush=True)
    gui.PumpMessages()


if __name__ == "__main__" and "--window" in sys.argv:
    _fixture()
    sys.exit()


from nowtime import desktop as d  # noqa: E402  (standalone Win32 fixture exits above)


def _fake():
    nodes = (
        d.Control(50004, "编辑", "正文", (60, 50, 120, 80), (1,), True, False),
        d.Control(50000, "按钮", "删除", (60, 85, 120, 115), (2,), True, True),
        d.Control(50000, "按钮", "确认", (60, 120, 120, 145), (3,), False, False),
    )
    return d.Snapshot(12, "单元测试", 23, (50, 50, 150, 150), nodes, "jpeg", time.monotonic())


class DesktopContract(unittest.TestCase):
    def test_descriptions_match(self):
        s = _fake()
        self.assertIn("你好", d.describe(s, {"type": "type", "id": 1, "text": "你好"}))
        self.assertIn("下", d.describe(s, {"type": "scroll", "steps": -1, "x": 300, "y": 0}))
        self.assertIn("(149, 149)", d.describe(s, {"type": "click", "x": 1000, "y": 1000}))
        self.assertIn("CTRL+A", d.describe(s, {"type": "key", "key": "ctrl+a"}))

    def test_invalid_never_dispatch(self):
        with patch.object(d, "_session") as session:
            for obj in (
                [],
                {},
                {"type": "key", "key": "win+r"},
                {"type": "key", "key": "enter"},
                {"type": "click", "id": 0},
                {"type": "click", "id": 2},
                {"type": "click", "id": 3},
                {"type": "click", "id": True},
                {"type": "click", "id": 1, "text": "bad"},
                {"type": "click", "x": 1001, "y": 0},
                {"type": "scroll", "x": 5, "y": 5, "steps": 0},
                {"type": "scroll", "x": 0.5, "y": 5, "steps": 1},
                {"type": "drag", "x": 0, "y": 5, "to_x": 10, "to_y": -1},
                {"type": "type", "id": 1, "text": "\u202eDanger"},
                {"type": "type", "id": 1, "text": "x\r\n"},
                {"type": "type", "id": 1, "text": "cmd.exe"},
                {"type": "type", "id": 1, "text": "x" * 201},
            ):
                with self.subTest(obj=obj), self.assertRaises(d.DesktopError):
                    d.execute(_fake(), obj)
            session.assert_not_called()

    def test_no_image_means_no_guessed_coordinates(self):
        from dataclasses import replace

        with self.assertRaises(d.DesktopError):
            d.describe(replace(_fake(), image=None), {"type": "click", "x": 1, "y": 1})

    def test_expired_snapshot(self):
        from dataclasses import replace

        with self.assertRaises(d.DesktopError):
            d.describe(replace(_fake(), created=0), {"type": "click", "id": 1})

    def test_cancel_before_start_does_not_activate_window(self):
        stop = threading.Event()
        stop.set()
        with patch.object(d, "_session") as session, self.assertRaisesRegex(d.DesktopError, "取消"):
            d.execute(_fake(), {"type": "click", "id": 1}, stop)
        session.assert_not_called()

    def test_cancel_between_click_and_typing(self):
        s = _fake()
        stop = threading.Event()

        def after_click(n, events, size):
            self.assertEqual([ev.body.mouse.flags for ev in events], [2, 4])
            stop.set()
            return n

        with (
            patch.object(d, "_session"),
            patch.object(d, "_target", return_value=(s.pid, s.title)),
            patch.object(d, "_rect", return_value=s.rect),
            patch.object(d, "_guard"),
            patch.object(d, "_check_hit"),
            patch.object(d, "_focus") as focus,
            patch.object(d.gui, "GetForegroundWindow", return_value=s.hwnd),
            patch.object(d.gui, "SetForegroundWindow"),
            patch.object(d.win32api, "SetCursorPos"),
            patch.object(d.gui, "GetCursorPos", return_value=s.controls[0].center),
            patch.object(d, "_user") as api,
        ):
            api.SendInput.side_effect = after_click
            with self.assertRaisesRegex(d.DesktopError, "取消"):
                d.execute(s, {"type": "type", "id": 1, "text": "请勿输入"}, stop)
            focus.assert_not_called()
            self.assertEqual(api.SendInput.call_count, 1)
            self.assertFalse(d._actions.locked())

    def test_cancel_after_focus_check_prevents_key_batch(self):
        stop = threading.Event()
        with (
            patch.object(d, "_focus", side_effect=lambda *_: stop.set()),
            patch.object(d, "_user") as api,
        ):
            with self.assertRaisesRegex(d.DesktopError, "取消"):
                d._type(None, _fake(), None, "请勿输入", stop)
            api.SendInput.assert_not_called()

    def test_cancel_mid_drag_releases_button_and_stops_moving(self):
        stop = threading.Event()
        with (
            patch.object(d, "_guard"),
            patch.object(d.gui, "GetCursorPos", return_value=(50, 50)),
            patch.object(d.win32api, "SetCursorPos", side_effect=lambda _: stop.set()) as move,
            patch.object(d, "_user") as api,
        ):
            api.SendInput.return_value = 1
            with self.assertRaisesRegex(d.DesktopError, "取消"):
                d._drag(_fake(), (50, 50), (80, 80), stop)
            self.assertEqual(move.call_count, 1)
            self.assertEqual(
                [op.args[1][0].body.mouse.flags for op in api.SendInput.call_args_list], [2, 4]
            )

    def test_lost_focus_stops(self):
        with patch.object(d.gui, "GetForegroundWindow", return_value=345):
            with self.assertRaises(d.DesktopError):
                d._guard(_fake())

    def test_interrupted_drag_releases_pointer(self):
        with (
            patch.object(d, "_guard", side_effect=[None] * 24 + [d.DesktopError()]),
            patch.object(d.gui, "GetCursorPos", return_value=(50, 50)),
            patch.object(d, "_send") as send,
        ):
            with self.assertRaises(d.DesktopError):
                d._drag(_fake(), (50, 50), (80, 80))
            self.assertEqual([op.args[0].body.mouse.flags for op in send.call_args_list], [2, 4])


@unittest.skipUnless(
    os.getenv("NOWTIME_GUI_TEST") == "1" or os.getenv("NOWTIME_WATCH_FIXTURE") == "1",
    "手动开启无副作用窗口验证",
)
class WindowTest(unittest.TestCase):
    def setUp(self):
        self.start_pos = gui.GetCursorPos() if self._testMethodName == "test_window" else None
        args = [sys.executable, str(Path(__file__).resolve()), "--window"]
        if self._testMethodName == "test_password":
            args.append("--password")
        self.app = subprocess.Popen(args, stdout=subprocess.PIPE, text=True)
        self.hwnd, self.pid = map(int, self.app.stdout.readline().split())
        self.addCleanup(self._finish)
        self.assertEqual(self.pid, win32process.GetWindowThreadProcessId(self.hwnd)[1])
        time.sleep(0.3)

    def _finish(self):
        if gui.IsWindow(self.hwnd) and self.pid == win32process.GetWindowThreadProcessId(self.hwnd)[1]:
            gui.PostMessage(self.hwnd, wc.WM_CLOSE, 0, 0)
        try:
            self.app.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.app.terminate()
            self.app.wait(timeout=3)
        self.app.stdout.close()
        if self.start_pos is not None:
            win32api.SetCursorPos(self.start_pos)

    def test_password(self):
        s = d.observe(self.hwnd)
        self.assertNotIn("test-mask-value", s.text)
        with self.assertRaisesRegex(d.DesktopError, "敏感"):
            d.observe(self.hwnd, vision=True)

    def test_worker(self):
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=2) as workers:
            future = workers.submit(d.observe, self.hwnd, False)
            self.assertIn("测试按钮", future.result(timeout=10).text)

    def test_visual_change(self):
        s = d.observe(self.hwnd, True)
        label = gui.GetDlgItem(self.hwnd, 102)
        with d._session():
            # Probe the real physical position of the changed label at any DPI.
            x, y, _, _ = gui.GetWindowRect(label)
        point = [(x + 19, y + 9)]
        d._compare_points(s, point)
        gui.SendMessage(label, wc.WM_SETTEXT, 0, "████████")
        gui.UpdateWindow(label)
        time.sleep(0.15)
        with self.assertRaisesRegex(d.DesktopError, "画面"):
            d._compare_points(s, point)

    @unittest.skipUnless(os.getenv("NOWTIME_GUI_TEST") == "1", "需要独占鼠标")
    def test_window(self):
        import ctypes

        def read(ident):
            handle = gui.GetDlgItem(self.hwnd, ident)
            buf = ctypes.create_unicode_buffer(256)
            gui.SendMessage(handle, wc.WM_GETTEXT, len(buf), ctypes.addressof(buf))
            return buf.value

        def perform(s, **action):
            d.describe(s, action)
            d.execute(s, action)
            time.sleep(0.1)

        s = d.observe(self.hwnd, True)
        self.assertTrue(base64.b64decode(s.image).startswith(b"\xff\xd8"))
        self.assertIn("测试按钮", s.text)
        button = next(i for i, n in enumerate(s.controls, 1) if n.name == "测试按钮")
        edit = next(i for i, n in enumerate(s.controls, 1) if n.role == d._EDIT)
        perform(s, type="click", id=button)
        self.assertEqual("clicked", read(102))
        perform(d.observe(self.hwnd), type="type", id=edit, text="你好NowTime")
        self.assertEqual("你好NowTime", read(103))
        perform(d.observe(self.hwnd), type="key", key="ctrl+a")
        self.assertEqual(
            (len("你好NowTime") << 16),
            gui.SendMessage(gui.GetDlgItem(self.hwnd, 103), wc.EM_GETSEL, 0, 0),
        )
        perform(d.observe(self.hwnd, True), type="scroll", x=350, y=650, steps=-1)
        self.assertEqual("wheel", read(102))
        perform(d.observe(self.hwnd, True), type="drag", x=300, y=750, to_x=650, to_y=750)
        self.assertEqual("dragged", read(102))
        old = d.observe(self.hwnd)
        gui.MoveWindow(self.hwnd, 190, 140, 530, 380, True)
        with self.assertRaises(d.DesktopError):
            d.execute(old, {"type": "click", "id": button})


if __name__ == "__main__":
    unittest.main()
