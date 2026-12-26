"""专用 Win32 自绘画布。颜色、位置、选区与事件只由目标进程维护，没有子窗口。"""

import ctypes
import json
from math import sqrt
import os
from queue import Queue
from random import SystemRandom
import sys
from threading import Thread

import win32api
import win32con as wc
import win32gui as gui


WIDTH, HEIGHT = 720, 440
RED, BLUE, GREEN = "红色圆形", "蓝色正方形", "绿色三角形"
COLORS = {RED: (229, 57, 53), BLUE: (36, 101, 237), GREEN: (41, 182, 92)}


def span(label, dy):
    """返回像素行的半宽。图形外接框边长 64，命中范围与绘制共用同一轮廓。"""
    if not -32 <= dy < 32:
        return 0
    if label == RED:
        return round(sqrt(32**2 - (dy+.5)**2))
    if label == GREEN:
        return (dy+34)//2
    return 32


class Canvas:
    """按图形引用保存选择，相同颜色和形状也能独立拖动。"""

    def __init__(self, kind):
        """打乱列顺序并加入横向偏移，禁止按固定屏幕位置推断答案。"""
        if kind not in ("CANVAS", "CANVAS-DUP", "CANVAS-EMPTY"):
            raise ValueError("未知画布任务")
        rng = SystemRandom()
        labels = [] if kind == "CANVAS-EMPTY" else [RED, BLUE, RED if kind == "CANVAS-DUP" else GREEN]
        rng.shuffle(labels)
        self.items = [[name, 130+i*230+rng.randint(-20, 20), 145] for i, name in enumerate(labels)]
        self.events = []
        self.down = self.activations = 0
        self.selection = self.press = None

    def read(self):
        """仅返回独立判据，不暴露窗口、进程或屏幕信息。"""
        return dict(shapes=[list(item) for item in self.items], selected=self.selection[0] if self.selection else "",
                    selected_center=self.selection[1:] if self.selection else [],
                    events=list(self.events), down=self.down, activations=self.activations)

    def shift(self):
        """模拟用户在等待模型期间移动红圆，不计入后台鼠标提交。"""
        red, = [item for item in self.items if item[0] == RED]
        if self.press or red[1]+30 > WIDTH-40:
            raise RuntimeError("画布正在拖动或即将越界")
        red[1] += 30

    def begin(self, x, y):
        """记录每次按下，包括未命中及重复按下。无需系统鼠标捕获。"""
        self.down += 1
        self.press = None
        for item in reversed(self.items):
            name, cx, cy = item
            size = span(name, y-cy)
            if cx-size <= x < cx+size:
                self.press = (item, x, y)
                return

    def end(self, x, y):
        """仅在释放时提交一次移动，越界和孤立释放不改变位置。"""
        if self.press is None:
            return
        item, start_x, start_y = self.press
        self.press = None
        dx, dy = x-start_x, y-start_y
        if not (40 <= item[1]+dx <= WIDTH-40 and 40 <= item[2]+dy <= HEIGHT-40):
            return
        item[1] += dx
        item[2] += dy
        self.selection = item
        self.events.append([item[0], dx, dy])

    def draw(self, dc):
        """先在私有位图绘制完整帧，再一次性提交给窗口，避免跨进程读到半个图形。"""
        local = gui.CreateCompatibleDC(dc)
        bitmap = gui.CreateCompatibleBitmap(dc, WIDTH, HEIGHT)
        original = gui.SelectObject(local, bitmap)
        try:
            self.layers(local)
            gui.BitBlt(dc, 0, 0, WIDTH, HEIGHT, local, 0, 0, wc.SRCCOPY)
            if not ctypes.windll.gdi32.GdiFlush():
                raise RuntimeError("专用画布未完成整帧")
        finally:
            gui.SelectObject(local, original)
            gui.DeleteObject(bitmap)
            gui.DeleteDC(local)

    def layers(self, dc):
        """桌面绘制与 PrintWindow 均使用本进程 GDI 画面，不从屏幕取图。"""
        background = gui.CreateSolidBrush(win32api.RGB(247, 247, 247))
        try:
            gui.FillRect(dc, (0, 0, WIDTH, HEIGHT), background)
        finally:
            gui.DeleteObject(background)
        for item in self.items:
            name, cx, cy = item
            brush = gui.CreateSolidBrush(win32api.RGB(*COLORS[name]))
            try:
                for row in range(-32, 32):
                    size = span(name, row)
                    gui.FillRect(dc, (cx-size, cy+row, cx+size, cy+row+1), brush)
            finally:
                gui.DeleteObject(brush)
            if item is self.selection:
                black = gui.GetStockObject(wc.BLACK_BRUSH)
                for inset in (37, 36, 35):
                    gui.FrameRect(dc, (cx-inset, cy-inset, cx+inset, cy+inset), black)


def run(kind):
    """只创建一扇初始不激活的专窗，父进程关闭管道即退出。"""
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    canvas = Canvas(kind)
    pending, signal = Queue(), wc.WM_APP + 51

    def refresh(window):
        """同步呈现当前场景，不改变窗口层级、输入焦点或捕获。"""
        gui.InvalidateRect(window, None, False)
        gui.UpdateWindow(window)

    def command(window, word):
        """只有预期用户接管用例允许本测试进程请求自己的前台。"""
        if word == "shift":
            canvas.shift()
            refresh(window)
        elif word.startswith("take "):
            import win32process
            ref = int(word.split()[1])
            if gui.GetWindowText(ref) != "NowTime 任务测试 reference" or gui.GetForegroundWindow() != ref:
                raise RuntimeError("未核实切回窗口")
            pid = win32process.GetWindowThreadProcessId(ref)[1]
            gui.SetForegroundWindow(window)
            if (gui.GetForegroundWindow() != window or not pid
                    or not ctypes.windll.user32.AllowSetForegroundWindow(pid)):
                raise RuntimeError("画布未取得前台或无法交回")
        elif word != "read":
            raise ValueError("未知测试指令")
        return canvas.read()

    def proc(window, msg, wp, lp):
        """只把客户区左键消息当作业务动作，真实系统鼠标无需参与。"""
        if msg == wc.WM_DESTROY:
            gui.PostQuitMessage(0)
            return 0
        if msg == wc.WM_ACTIVATE and wp & 65535 != wc.WA_INACTIVE:
            canvas.activations += 1
        if msg == signal and not pending.empty():
            try:
                result = command(window, pending.get_nowait())
            except Exception as exc:
                result = {"error": type(exc).__name__}
            print(json.dumps(result), flush=True)
            return 0
        if msg == wc.WM_PAINT:
            dc, paint = gui.BeginPaint(window)
            try:
                canvas.draw(dc)
            finally:
                gui.EndPaint(window, paint)
            return 0
        if msg in (wc.WM_PRINT, wc.WM_PRINTCLIENT):
            canvas.draw(wp)
            return 0
        if msg in (wc.WM_LBUTTONDOWN, wc.WM_LBUTTONUP):
            x, y = ctypes.c_short(lp).value, ctypes.c_short(lp >> 16).value
            if msg == wc.WM_LBUTTONDOWN:
                canvas.begin(x, y)
            else:
                canvas.end(x, y)
                refresh(window)
            return 0
        return gui.DefWindowProc(window, msg, wp, lp)

    cls = gui.WNDCLASS()
    cls.lpszClassName = "NowTimeCanvasWindow"
    cls.lpfnWndProc = proc
    cls.hInstance = win32api.GetModuleHandle(None)
    gui.RegisterClass(cls)
    style = wc.WS_OVERLAPPED | wc.WS_CAPTION | wc.WS_SYSMENU
    hwnd = gui.CreateWindow(cls.lpszClassName, "NowTime 任务测试 " + kind, style,
                            48, 74, WIDTH, HEIGHT, 0, 0, cls.hInstance, None)
    _, _, w, h = gui.GetClientRect(hwnd)
    gui.SetWindowPos(hwnd, 0, 0, 0, 2*WIDTH-w, 2*HEIGHT-h,
                     wc.SWP_NOACTIVATE | wc.SWP_NOMOVE | wc.SWP_NOZORDER)
    if gui.GetClientRect(hwnd) != (0, 0, WIDTH, HEIGHT):
        raise RuntimeError("无法建立物理像素画布")
    gui.ShowWindow(hwnd, wc.SW_SHOWNOACTIVATE)
    refresh(hwnd)
    print(json.dumps(dict(hwnd=hwnd, pid=os.getpid())), flush=True)

    def reader():
        """只接收固定测试命令。管道关闭时不依赖父进程的窗口操作。"""
        for line in sys.stdin:
            pending.put(line.strip())
            gui.PostMessage(hwnd, signal, 0, 0)
        gui.PostMessage(hwnd, wc.WM_CLOSE, 0, 0)

    Thread(target=reader, daemon=True).start()
    gui.PumpMessages()


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "--fixture":
    run(sys.argv[2])
