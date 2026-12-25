"""Disposable nested HWND, owned dialog and separate-process verification app."""


from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import win32api
import win32con as wc
import win32event
import win32gui as gui
import win32process
import winerror

TITLE = "NowTime · 多窗口验证"
CLASS = "NowTimeFamilySample"
PANE = "NowTimeEmbeddedPane"
DIALOG = "NowTime · 窗口选项"
PROCESS = "NowTime · 独立工具"
SIBLING = "NowTime · 旁窗"
MODAL = 201
CHILD = 202
UNTITLED = 203
OTHER = 204
EMBED = 205
MASKED = 206
REGISTER = wc.WM_APP + 1
QUERY = wc.WM_APP + 2
instance = win32api.GetModuleHandle(None)


def create(kind, text, style, x, y, width, height, parent=0, ident=0, extra=0):
    return gui.CreateWindowEx(
        extra, kind, text, style, x, y, width, height, parent, ident, instance, None
    )


def item(parent, kind, text, x, y, width, ident, style=0):
    return create(kind, text, wc.WS_VISIBLE | wc.WS_CHILD | style, x, y, width, 34, parent, ident)


def show(hwnd):
    gui.ShowWindow(hwnd, wc.SW_SHOWNOACTIVATE)
    gui.UpdateWindow(hwnd)


def checkbox(parent, label, ident=120):
    return item(parent, "BUTTON", label, 20, 58, 235, ident, wc.BS_AUTOCHECKBOX)


def pane_proc(hwnd, msg, wp, lp):
    if msg == wc.WM_COMMAND and wp == 120:
        on = gui.SendMessage(gui.GetDlgItem(hwnd, 120), wc.BM_GETCHECK, 0, 0)
        gui.SetWindowText(gui.GetDlgItem(hwnd, 119), "已开启网格" if on else "未开启网格")
    return gui.DefWindowProc(hwnd, msg, wp, lp)


def register(name, proc):
    cls = gui.WNDCLASS()
    cls.lpszClassName = name
    cls.lpfnWndProc = proc
    cls.hInstance = instance
    cls.hbrBackground = wc.COLOR_WINDOW + 1
    cls.hCursor = gui.LoadCursor(0, wc.IDC_ARROW)
    gui.RegisterClass(cls)


def secondary(parent, mode):
    def proc(hwnd, msg, wp, lp):
        if msg == wc.WM_COMMAND and wp == 121:
            gui.DestroyWindow(hwnd)
            return 0
        if msg == wc.WM_DESTROY:
            gui.PostQuitMessage(0)
            return 0
        return gui.DefWindowProc(hwnd, msg, wp, lp)

    register(CLASS, proc)
    if mode == EMBED:
        hwnd = create(
            CLASS, "", wc.WS_CHILD | wc.WS_VISIBLE | wc.WS_BORDER, 285, 142, 235, 130, parent, mode
        )
    else:
        hwnd = create(CLASS, PROCESS, wc.WS_OVERLAPPEDWINDOW, 250, 255, 340, 230)
    item(hwnd, "STATIC", "独立进程的内容", 20, 16, 180, 119)
    checkbox(hwnd, "显示行号")
    if mode == CHILD:
        item(hwnd, "BUTTON", "返回主界面", 20, 108, 170, 121)
    show(hwnd)
    gui.PostMessage(parent, REGISTER, mode, hwnd)
    gui.PumpMessages()


def main():
    other = {}
    children = {}

    def remember(key, handle):
        other[key] = (handle, win32process.GetWindowThreadProcessId(handle)[1])

    def existing(key):
        win, pid = other.get(key, (0, 0))
        if (
            win
            and gui.IsWindow(win)
            and gui.GetClassName(win) == CLASS
            and win32process.GetWindowThreadProcessId(win)[1] == pid
        ):
            return win
        return 0

    def proc(hwnd, msg, wp, lp):
        if msg == QUERY:
            return existing(wp)
        if msg == REGISTER:
            if wp in children and gui.IsWindow(lp) and gui.GetClassName(lp) == CLASS:
                remember(wp, lp)
            return 0
        if msg == wc.WM_COMMAND and wp == 121:
            gui.DestroyWindow(hwnd)
            return 0
        if msg == wc.WM_COMMAND and hwnd == root:
            if wp == MASKED:
                item(pane, "EDIT", "test-mask-value", 12, 10, 215, MASKED, wc.ES_PASSWORD)
            if wp in (MODAL, UNTITLED, OTHER) and not existing(wp):
                modal = wp != OTHER
                title = DIALOG if wp == MODAL else (SIBLING if wp == OTHER else "")
                dialog = create(
                    CLASS, title, wc.WS_OVERLAPPEDWINDOW, 315, 250, 350, 220, hwnd if modal else 0
                )
                remember(wp, dialog)
                item(
                    dialog, "STATIC", "弹窗中的内容" if modal else "同进程的独立窗口", 20, 16, 270, 119
                )
                checkbox(dialog, "显示标尺")
                item(dialog, "BUTTON", "返回主界面", 20, 108, 170, 121)
                if modal:
                    gui.EnableWindow(hwnd, False)
                show(dialog)
            if wp in (CHILD, EMBED) and (wp not in children or children[wp].poll() is not None):
                children[wp] = subprocess.Popen(
                    [sys.executable, str(Path(__file__).resolve()), "--secondary", str(hwnd), str(wp)]
                )
            return 0
        if msg == wc.WM_DESTROY:
            if hwnd == root:
                for key in (CHILD, EMBED):
                    if existing(key):
                        gui.PostMessage(existing(key), wc.WM_CLOSE, 0, 0)
                gui.PostQuitMessage(0)
            elif hwnd in (existing(MODAL), existing(UNTITLED)) and gui.IsWindow(root):
                gui.EnableWindow(root, True)
            return 0
        return gui.DefWindowProc(hwnd, msg, wp, lp)

    root = 0
    register(CLASS, proc)
    register(PANE, pane_proc)
    root = create(CLASS, TITLE, wc.WS_OVERLAPPEDWINDOW, 100, 140, 570, 380)
    item(root, "STATIC", "试试选中内嵌区域，或让桌宠跟随新打开的窗口。", 20, 15, 500, 100)
    item(root, "BUTTON", "打开弹窗", 20, 58, 147, MODAL)
    item(root, "BUTTON", "打开子进程", 182, 58, 155, CHILD)
    item(root, "BUTTON", "嵌入子进程", 352, 58, 164, EMBED)
    item(root, "STATIC", "内嵌区域", 20, 105, 170, 101)
    outer = create(PANE, "", wc.WS_VISIBLE | wc.WS_CHILD | wc.WS_BORDER, 20, 142, 245, 130, root, 109)
    pane = create(PANE, "", wc.WS_VISIBLE | wc.WS_CHILD, 4, 4, 232, 119, outer, 110)
    item(pane, "STATIC", "未开启网格", 20, 15, 170, 119)
    checkbox(pane, "显示网格")
    item(root, "STATIC", "每个窗口都有独立的显示选项，关闭后不保存。", 20, 287, 500, 102)
    show(root)
    if sys.stdout:
        print(root, os.getpid(), flush=True)
    gui.PumpMessages()
    for child in children.values():
        child.wait(timeout=5)


def single_instance(name=r"Local\NowTime.WindowFamily.Verification"):
    """Keep at most one manually launched verification window per desktop session."""
    lock = win32event.CreateMutex(None, False, name)
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        lock.Close()
        return
    try:
        main()
    finally:
        lock.Close()


if __name__ == "__main__":
    if "--secondary" in sys.argv:
        secondary(int(sys.argv[-2]), int(sys.argv[-1]))
    elif "--once" in sys.argv:
        single_instance()
    else:
        main()
