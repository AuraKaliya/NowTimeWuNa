"""创建只记录自身输入的练习窗口。"""

import os
import sys
import win32api
import win32con as wc
import win32gui as gui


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


if __name__ == "__main__":
    _fixture()
