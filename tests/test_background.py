"""Window-local automation tests. No physical keyboard, pointer or user windows."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import win32api
import win32con as wc
import win32gui as gui
import win32process

_CLASS = "NowTimeBackgroundTest"


def _window():
    instance = win32api.GetModuleHandle(None)
    status = 0

    def proc(hwnd, msg, wp, lp):
        if msg == wc.WM_CLOSE:
            gui.DestroyWindow(hwnd)
            gui.PostQuitMessage(0)
            return 0
        if status:
            if msg == wc.WM_COMMAND and wp == 101:
                gui.SetWindowText(status, "clicked")
            elif msg == wc.WM_MOUSEWHEEL:
                gui.SetWindowText(status, "wheel")
                return 0
            elif msg == wc.WM_MOUSEMOVE and wp & wc.MK_LBUTTON:
                gui.SetWindowText(status, "dragged")
                return 0
            elif msg == wc.WM_LBUTTONUP:
                gui.SetWindowText(status, "released")
                return 0
        return gui.DefWindowProc(hwnd, msg, wp, lp)

    klass = gui.WNDCLASS()
    klass.lpszClassName = _CLASS
    klass.lpfnWndProc = proc
    klass.hbrBackground = wc.COLOR_WINDOW + 1
    klass.hInstance = instance
    gui.RegisterClass(klass)

    def create(title):
        return gui.CreateWindowEx(
            wc.WS_EX_TOOLWINDOW,
            _CLASS,
            title,
            wc.WS_OVERLAPPEDWINDOW,
            97,
            90,
            420,
            315,
            0,
            0,
            instance,
            None,
        )

    hwnd = create("NowTime · 后台操作验证")

    def child(typ, text, ident, x, y, flags=0):
        return gui.CreateWindow(
            typ, text, wc.WS_CHILD | wc.WS_VISIBLE | flags, x, y, 174, 32, hwnd, ident, instance, None
        )

    child("BUTTON", "测试按钮", 101, 10, 10)
    status = child("STATIC", "idle", 102, 210, 10)
    child("EDIT", "", 103, 10, 55, wc.WS_BORDER | wc.ES_AUTOHSCROLL)
    child("BUTTON", "删除", 104, 210, 55)
    child("BUTTON", "操作示例", 105, 10, 105, wc.BS_AUTOCHECKBOX)
    if "--password" in sys.argv:
        child("EDIT", "private", 106, 210, 105, wc.WS_BORDER | wc.ES_PASSWORD)
    cover = create("NowTime · 遮挡层")
    for item in (hwnd, cover):
        gui.ShowWindow(item, wc.SW_SHOWNOACTIVATE)
        gui.SetWindowPos(
            item, wc.HWND_TOP, 0, 0, 0, 0, wc.SWP_NOACTIVATE | wc.SWP_NOMOVE | wc.SWP_NOSIZE
        )
        gui.UpdateWindow(item)
    gui.SetWindowPos(hwnd, cover, 0, 0, 0, 0, wc.SWP_NOACTIVATE | wc.SWP_NOMOVE | wc.SWP_NOSIZE)
    print(hwnd, cover, os.getpid(), flush=True)
    gui.PumpMessages()


if __name__ == "__main__" and "--window" in sys.argv:
    _window()
    sys.exit()


def _owner(hwnd, pid):
    return (
        gui.IsWindow(hwnd)
        and gui.GetClassName(hwnd) == _CLASS
        and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
    )


def _read(hwnd, ident):
    child = gui.GetDlgItem(hwnd, ident)
    data = ctypes.create_unicode_buffer(300)
    gui.SendMessage(child, wc.WM_GETTEXT, len(data), ctypes.addressof(data))
    return data.value


from nowtime import background as bg  # noqa: E402
from nowtime import desktop as d  # noqa: E402

_CLICK = {"type": "click", "id": 1}
_DRAG = {"type": "drag", "x": 180, "y": 760, "to_x": 680, "to_y": 760}
_SCROLL = {"type": "scroll", "x": 500, "y": 760, "steps": -1}


class PointerTests(unittest.TestCase):
    def setUp(self):
        btn = d.Control(50000, "按钮", "显示预览", (-99, 21, -89, 31), (42, 18), True, False)
        self.snap = d.Snapshot(101, "示例", 100, (-100, 20, 1, 221), (btn,), "img", time.monotonic())

    def test_position_is_pure_including_negative_screen_coordinates(self):
        self.assertEqual(bg.point(self.snap, _CLICK), (-94, 26))
        self.assertEqual(bg.point(self.snap, _DRAG), (-32, 172))
        self.assertEqual(bg.point(self.snap, _SCROLL), (-50, 172))
        self.assertIsNone(bg.point(self.snap, {"type": "key", "key": "ctrl+a"}))

    def test_virtual_uia_patterns_never_use_native_input(self):
        node = Mock(
            CurrentNativeWindowHandle=0,
            CurrentName="预览",
            CurrentClassName="Viewer",
            CurrentIsEnabled=True,
            CurrentIsPassword=False,
            CurrentIsOffscreen=False,
        )
        node.GetCurrentPropertyValueEx.return_value = 0
        with (
            patch.object(bg, "_guard"),
            patch.object(bg, "_message", side_effect=AssertionError),
            patch.object(d, "_UI"),
        ):
            for role, action, pattern, method, args in (
                (50000, _CLICK, "Invoke", "Invoke", ()),
                (50002, _CLICK, "Toggle", "Toggle", ()),
                (50007, _CLICK, "SelectionItem", "Select", ()),
                (d._EDIT, {"type": "type", "text": "虚拟输入"}, "Value", "SetValue", ("虚拟输入",)),
            ):
                control = replace(
                    self.snap.controls[0], role=role, checked=False if role == 50002 else None
                )
                provider = Mock(CurrentIsReadOnly=False, CurrentValue="")
                with patch.object(bg, "_pattern", return_value=provider) as choose:
                    bg._apply(self.snap, node, control, action, None)
                choose.assert_called_once_with(node, pattern)
                getattr(provider, method).assert_called_once_with(*args)
        node.CurrentIsPassword = True
        with self.assertRaises(d.DesktopError):
            bg._safe(node)

    def test_nested_uia_scroll_uses_inner_provider(self):
        control = replace(self.snap.controls[0], role=50008)
        s = replace(self.snap, controls=(control,))
        hit, inner = Mock(), Mock()
        provider = Mock(CurrentVerticallyScrollable=True)
        with (
            patch.object(bg, "_find", return_value=inner),
            patch.object(bg, "_pattern", return_value=provider) as choose,
        ):
            self.assertIs(bg._scroll_provider(None, None, s, hit, [control], None), provider)
        choose.assert_called_once_with(inner, "Scroll")

    def test_reject_invalid_input_before_accessing_window(self):
        with patch.object(d, "_session", side_effect=AssertionError):
            for action in (
                {"type": "key", "key": "ctrl+a"},
                dict(_CLICK, id=2),
                dict(_DRAG, to_x=1001),
                dict(_SCROLL, steps=0),
            ):
                with self.assertRaises(d.DesktopError):
                    bg.execute(self.snap, action)
            with self.assertRaises(d.DesktopError):
                bg.execute(replace(self.snap, image=None), _DRAG)
            stop = threading.Event()
            stop.set()
            with self.assertRaisesRegex(d.DesktopError, "取消"):
                bg.execute(self.snap, _CLICK, stop)


@unittest.skipUnless(
    os.getenv("NOWTIME_WATCH_FIXTURE") == "1" or os.getenv("NOWTIME_GUI_TEST") == "1",
    "手动开启无副作用窗口验证",
)
class CoveredWindowTests(unittest.TestCase):
    def setUp(self):
        args = [sys.executable, str(Path(__file__).resolve()), "--window"]
        if self._testMethodName == "test_password":
            args.append("--password")
        app = subprocess.Popen(args, stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.finish, app)
        self.hwnd, cover, self.pid = map(int, app.stdout.readline().split())
        self.assertTrue(_owner(self.hwnd, self.pid) and _owner(cover, self.pid))
        time.sleep(0.15)
        self.assertEqual(gui.GetWindowRect(cover), gui.GetWindowRect(self.hwnd))
        windows = []
        gui.EnumWindows(lambda h, _: windows.append(h) if h in (self.hwnd, cover) else None, None)
        self.assertEqual(windows, [cover, self.hwnd])
        self.assertNotIn(gui.GetForegroundWindow(), windows)
        for mod, name in [
            (d, "_send"),
            (gui, "SetForegroundWindow"),
            (win32api, "SetCursorPos"),
            (gui, "WindowFromPoint"),
        ]:
            trap = patch.object(mod, name, side_effect=AssertionError("禁止前台操作"))
            trap.start()
            self.addCleanup(trap.stop)

    def finish(self, app):
        if _owner(getattr(self, "hwnd", 0), getattr(self, "pid", 0)):
            gui.PostMessage(self.hwnd, wc.WM_CLOSE, 0, 0)
        try:
            app.wait(timeout=3)
        except subprocess.TimeoutExpired:
            app.terminate()
            app.wait(timeout=3)
        app.stdout.close()

    def run_action(self, snap, action, stop=None):
        self.assertTrue(_owner(self.hwnd, self.pid))
        strict = os.getenv("NOWTIME_IDLE_POINTER") == "1"
        if strict:
            # Require an idle interval first so normal use isn't mistaken for an
            # application event. Never inject a corrective motion on failure.
            for _ in range(12):
                before = (gui.GetForegroundWindow(), gui.GetCursorPos())
                time.sleep(0.16)
                if before == (gui.GetForegroundWindow(), gui.GetCursorPos()):
                    break
            else:
                self.skipTest("鼠标仍在使用，无静止窗口可核对")
        try:
            bg.execute(snap, action, stop)
        finally:
            self.assertNotEqual(gui.GetForegroundWindow(), self.hwnd)
            # Only compare raw positions on an idle machine. Never restore or move the pointer.
            if strict:
                after = (gui.GetForegroundWindow(), gui.GetCursorPos())
                self.assertTrue(before[0] == after[0], "前台窗口改变")
                self.assertTrue(before[1] == after[1], "鼠标位置改变")

    def test_button_toggle_edit(self):
        s = d.observe(self.hwnd)
        button = next(c for c in s.controls if c.name == "测试按钮")
        self.run_action(replace(s, controls=(button,)), _CLICK)
        self.assertEqual("clicked", _read(self.hwnd, 102))
        s = d.observe(self.hwnd)
        toggle = next(c for c in s.controls if c.role == 50002)
        filtered = replace(s, controls=(toggle,))
        self.run_action(filtered, _CLICK)
        self.assertEqual(1, gui.SendMessage(gui.GetDlgItem(self.hwnd, 105), wc.BM_GETCHECK, 0, 0))
        with self.assertRaisesRegex(d.DesktopError, "勾选"):
            self.run_action(filtered, _CLICK)
        s = d.observe(self.hwnd)
        edit = next(c for c in s.controls if c.role == d._EDIT)
        s = replace(s, controls=(edit,))
        self.run_action(s, {"type": "type", "id": 1, "text": "你好NowTime"})
        self.assertEqual("你好NowTime", _read(self.hwnd, 103))
        with self.assertRaisesRegex(d.DesktopError, "已有内容"):
            self.run_action(s, {"type": "type", "id": 1, "text": "覆盖"})
        self.assertEqual("你好NowTime", _read(self.hwnd, 103))

    def test_stale_target_and_dangerous_button(self):
        s = d.observe(self.hwnd, True)
        button = next(c for c in s.controls if c.name == "测试按钮")
        danger = next(c for c in s.controls if c.name == "删除")
        with patch.object(bg, "_message", side_effect=AssertionError):
            for case in (
                replace(s, pid=0),
                replace(s, controls=(replace(button, name="旧名称"),)),
                replace(s, controls=(danger,)),
                replace(s, controls=(replace(danger, blocked=False),)),
            ):
                with self.assertRaises(d.DesktopError):
                    self.run_action(case, _CLICK)
            with self.assertRaises(d.DesktopError):
                self.run_action(s, {"type": "click", "x": 700, "y": 255})
            with self.assertRaises(d.DesktopError):
                self.run_action(s, {"type": "click", "x": 500, "y": 760})
            # Drag validation is independent of Windows' hover animation on the
            # delete button. Use the exact captured fixture for this geometry test.
            self.enterContext(patch.object(d, "_capture", return_value=s.image))
            with self.assertRaisesRegex(d.DesktopError, "过短"):
                self.run_action(s, dict(_DRAG, to_x=_DRAG["x"]))
            with self.assertRaisesRegex(d.DesktopError, "画布"):
                self.run_action(s, dict(_DRAG, to_x=700, to_y=255))

    def test_display_route_preserves_filtered_controls(self):
        """Synthetic monitor image built solely from the private fixture's own capture."""
        import base64
        from io import BytesIO

        from PIL import Image

        from nowtime import displays, watch

        s = d.observe(self.hwnd, True)
        button = next(c for c in s.controls if c.name == "测试按钮")
        toggle = next(c for c in s.controls if c.role == 50002)
        left, top, right, bottom = s.rect
        rect = (left - 320, top - 320, left - 320 + 2560, top - 320 + 1440)
        image = Image.new("RGB", (2560, 1440))
        with Image.open(BytesIO(base64.b64decode(s.image))) as target:
            image.paste(target, (320, 320))
        layer = watch._Layer(
            self.hwnd, (320, 320, 320 + right - left, 320 + bottom - top), (s.pid, s.title)
        )
        mask = Image.new("L", image.size)
        edit = next(c for c in s.controls if c.role == d._EDIT)
        a, b, c, e = edit.box
        mask.paste(255, (a - rect[0], b - rect[1], c - rect[0], e - rect[1]))
        with d._session() as api:
            bound = displays.catalog(api, 21, rect, "模拟显示器", s.created, [layer], mask, None)
        image.paste((32, 32, 32), (0, 0, *image.size), mask)
        screen = displays.present(bound, image)
        client = screen.regions[0].client
        self.assertIsNotNone(client)
        self.assertNotIn(edit, screen.controls)
        self.assertIn(toggle, screen.controls)
        self.assertIn(button, screen.controls)

        def apply(action, hwnd):
            target, local = displays.bind(screen, action)
            self.assertIs(client, target)
            with (
                patch.object(watch, "_monitor", return_value=(rect, "模拟显示器")),
                patch.object(gui, "WindowFromPoint", return_value=hwnd),
            ):
                ready = displays.materialize(screen, target, local, None)
            self.run_action(ready, local)

        apply(dict(_CLICK, id=screen.controls.index(button) + 1), gui.GetDlgItem(self.hwnd, 101))
        self.assertEqual("clicked", _read(self.hwnd, 102))
        x, y = toggle.center
        check = gui.GetDlgItem(self.hwnd, 105)
        apply(
            {
                "type": "click",
                "x": round((x - rect[0]) * 1000 / 2559),
                "y": round((y - rect[1]) * 1000 / 1439),
            },
            check,
        )
        self.assertEqual(gui.SendMessage(check, wc.BM_GETCHECK, 0, 0), 1)

    def test_click_scroll_drag(self):
        self.run_action(d.observe(self.hwnd, True), {"type": "click", "x": 230, "y": 95})
        self.assertEqual("clicked", _read(self.hwnd, 102))
        self.run_action(d.observe(self.hwnd, True), _SCROLL)
        self.assertEqual("wheel", _read(self.hwnd, 102))
        self.run_action(d.observe(self.hwnd, True), _DRAG)
        self.assertEqual("released", _read(self.hwnd, 102))

    def test_drag_interruption_releases_only_local_button(self):
        stop = threading.Event()
        dispatch = bg._message
        messages = []

        def intercept(h, msg, wp, lp):
            self.assertEqual(h, self.hwnd)
            messages.append(msg)
            result = dispatch(h, msg, wp, lp)
            if msg == wc.WM_MOUSEMOVE:
                stop.set()
            return result

        with patch.object(bg, "_message", intercept), self.assertRaisesRegex(d.DesktopError, "取消"):
            self.run_action(d.observe(self.hwnd, True), _DRAG, stop)
        self.assertEqual([wc.WM_LBUTTONDOWN, wc.WM_MOUSEMOVE, wc.WM_LBUTTONUP], messages)
        self.assertEqual("released", _read(self.hwnd, 102))

    def test_password(self):
        s = d.observe(self.hwnd)
        self.assertEqual(sum(c.role == d._EDIT for c in s.controls), 1)
        with self.assertRaisesRegex(d.DesktopError, "敏感"):
            d.observe(self.hwnd, True)


@unittest.skipUnless(os.getenv("NOWTIME_WATCH_FIXTURE") == "1", "手动开启跨进程窗口验证")
class ChildWindowTests(unittest.TestCase):
    def test_nested_and_embedded_process(self):
        import window_family as f

        app = subprocess.Popen(
            [sys.executable, str(Path(f.__file__).resolve())], stdout=subprocess.PIPE, text=True
        )
        hwnd, pid = map(int, app.stdout.readline().split())

        def ours():
            return (
                gui.IsWindow(hwnd)
                and gui.GetClassName(hwnd) == f.CLASS
                and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
            )

        def finish():
            if ours():
                gui.PostMessage(hwnd, wc.WM_CLOSE, 0, 0)
            app.wait(timeout=8)
            app.stdout.close()

        self.addCleanup(finish)

        def click(target, name):
            self.assertTrue(ours() and d.within(hwnd, target))
            s = d.observe(target)
            c = next(c for c in s.controls if c.name == name)
            bg.execute(replace(s, controls=(c,)), _CLICK)
            self.assertNotEqual(gui.GetForegroundWindow(), hwnd)
            return c

        for src, name in ((gui, "SetForegroundWindow"), (win32api, "SetCursorPos"), (d, "_send")):
            self.enterContext(patch.object(src, name, side_effect=AssertionError(name)))
        self.assertTrue(ours())
        pane = gui.GetDlgItem(gui.GetDlgItem(hwnd, 109), 110)
        click(pane, "显示网格")
        self.assertEqual(_read(pane, 119), "已开启网格")
        click(hwnd, "嵌入子进程")
        end = time.monotonic() + 5
        while time.monotonic() < end and ours():
            child = gui.SendMessage(hwnd, f.QUERY, f.EMBED, 0)
            if child:
                break
            time.sleep(0.03)
        else:
            self.fail("嵌入子进程没有就绪")
        self.assertNotEqual(win32process.GetWindowThreadProcessId(child)[1], pid)
        node = click(hwnd, "显示行号")
        check = gui.GetDlgItem(child, 120)
        self.assertEqual(gui.SendMessage(check, wc.BM_GETCHECK, 0, 0), 1)
        with self.assertRaises(d.DesktopError):
            bg.execute(replace(d.observe(pane), controls=(replace(node, checked=True),)), _CLICK)
        self.assertEqual(gui.SendMessage(check, wc.BM_GETCHECK, 0, 0), 1)
        click(child, "显示行号")
        self.assertEqual(gui.SendMessage(check, wc.BM_GETCHECK, 0, 0), 0)
