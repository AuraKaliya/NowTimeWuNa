"""管理专用多窗口测试进程。"""

from __future__ import annotations

import subprocess
import sys
from contextlib import contextmanager
import win32con as wc
import win32gui as gui
import win32process
from tests.desktop.fixtures import window_family as f
from nowtime.adapters.windows import watch


@contextmanager
def family():
    child = subprocess.Popen(
        [sys.executable, str(f.__file__)], stdout=subprocess.PIPE, text=True
    )
    hwnd, pid = map(int, child.stdout.readline().split())
    try:
        assert (
            gui.GetClassName(hwnd) == f.CLASS and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
        )
        yield watch.Source(hwnd, f.TITLE, pid, False)
    finally:
        if (
            gui.IsWindow(hwnd)
            and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
            and gui.GetClassName(hwnd) == f.CLASS
        ):
            gui.PostMessage(hwnd, wc.WM_CLOSE, 0, 0)
        child.wait(timeout=9)
        child.stdout.close()
