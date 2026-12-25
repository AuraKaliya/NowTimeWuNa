"""独立后台控件练习窗口，不加载应用或测试执行器。"""

from __future__ import annotations
import os
import sys
import win32api
import win32con as wc
import win32gui as gui

_CLASS = "NowTimeBackgroundTest"


def _window():
    """创建目标窗口和遮挡窗口，向父进程报告专用句柄。"""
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
