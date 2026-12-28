"""专用窗口族的建立、验证与销毁。"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch
import win32con as wc
import win32gui as gui
import win32process
from tests.desktop.fixtures import window_family as f
from tests.desktop.fixtures.task_host import check_session_input
from nowtime.adapters.windows import foreground as d
from nowtime.adapters.windows import window_tree as t


@unittest.skipUnless(os.getenv("NOWTIME_WATCH_FIXTURE") == "1", "需启用专用测试窗口")
class WindowFixture(unittest.TestCase):
    def setUp(self):
        check_session_input()
        self.app = subprocess.Popen(
            [sys.executable, str(Path(f.__file__).resolve())], stdout=subprocess.PIPE, text=True
        )
        self.hwnd, self.pid = map(int, self.app.stdout.readline().split())
        self.addCleanup(self.close)
        self.tops = [self.hwnd]
        self.enterContext(patch.object(t, "_tops", lambda: list(self.tops)))
        self.foreground = self.enterContext(
            patch.object(gui, "GetForegroundWindow", return_value=self.hwnd)
        )
        for src, name in [(gui, "SetForegroundWindow"), (d.win32api, "SetCursorPos"), (d, "_send")]:
            self.enterContext(patch.object(src, name, side_effect=AssertionError(name)))
        self.assertTrue(self.ours())
        self.g = t.Family(self.hwnd, self.pid, f.TITLE)

    def ours(self):
        return (
            gui.IsWindow(self.hwnd)
            and gui.GetClassName(self.hwnd) == f.CLASS
            and win32process.GetWindowThreadProcessId(self.hwnd)[1] == self.pid
        )

    def close(self):
        if self.ours():
            gui.PostMessage(self.hwnd, wc.WM_CLOSE, 0, 0)
        self.app.wait(timeout=8)
        self.app.stdout.close()

    def wait(self, fn):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            check_session_input()
            v = fn()
            if v:
                return v
            time.sleep(0.025)
        self.fail("fixture timeout")

    def spawn(self, ident):
        self.assertTrue(self.ours())
        check_session_input()
        gui.PostMessage(self.hwnd, wc.WM_COMMAND, ident, 0)
        child = self.wait(lambda: gui.SendMessage(self.hwnd, f.QUERY, ident, 0))
        self.assertEqual(gui.GetClassName(child), f.CLASS)
        if ident != f.EMBED:
            self.tops.insert(0, child)
        return child

    def dismiss(self, key, win):
        self.assertTrue(self.ours())
        self.assertEqual(gui.SendMessage(self.hwnd, f.QUERY, key, 0), win)
        gui.PostMessage(win, wc.WM_CLOSE, 0, 0)
        self.wait(lambda: not gui.IsWindow(win))
        if win in self.tops:
            self.tops.remove(win)


def assert_masked(case, snapshot, edit):
    """专用密码框的真实位置在预览中必须遮挡，不能以删标签或整页空白代替。"""
    import base64
    from io import BytesIO
    from PIL import Image
    import win32gui

    left, top, right, bottom = win32gui.GetWindowRect(edit)
    x, y, r, b = snapshot.rect
    cx, cy = (left + right)//2, (top + bottom)//2
    case.assertTrue(any(a <= cx < c and t <= cy < h for a,t,c,h in snapshot.redactions))
    case.assertNotIn("test-mask-value", snapshot.text)
    case.assertNotIn("private", snapshot.text)
    with Image.open(BytesIO(base64.b64decode(snapshot.image))) as image:
        pos = round((cx-x)*image.width/(r-x)), round((cy-y)*image.height/(b-y))
        case.assertLess(max(image.getpixel(pos)), 100)
        case.assertGreater(max(hi for lo, hi in image.getextrema()), 100)
