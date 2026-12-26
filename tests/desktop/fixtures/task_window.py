"""实机任务的隔离参照窗口与标准 Windows 控件。只在所属进程中处理固定命令。"""

import ctypes
import json
import os
import sys
import threading
from queue import Queue

import win32api
import win32con as wc
import win32gui as gui


class Motion:
    """仅在参照主窗的同步调用内接收定向移动。普通系统消息不参与计数。"""

    # 低位鼠标键和修饰键全部为零。高位仅用作本进程合成消息的标记。
    MARK = 0x4E540000

    def __init__(self):
        """发送序号和窗口过程实收次数独立累计，任何缺失永久保留。"""
        self.sent = self.moves = 0
        self.armed = False
        self.valid = True

    @staticmethod
    def point(index):
        """左侧留白中往返。子控件的横坐标均从 18 开始。"""
        return 4 + index % 10, 12 + abs(index * 3 % 160 - 80)

    def send(self, hwnd):
        """不调用系统输入接口，不切换焦点，不改变捕获状态。"""
        self.sent += 1
        x, y = self.point(self.sent)
        if gui.ChildWindowFromPoint(hwnd, (x, y)) != hwnd:
            self.valid = False
            return
        self.armed = True
        try:
            gui.SendMessage(hwnd, wc.WM_MOUSEMOVE, self.MARK, (y << 16) | x)
        finally:
            self.armed = False
            self.valid &= self.moves == self.sent

    def receive(self, wp, lp):
        """按实收序号重算下一落点。重复、乱序和未经请求的标记消息均判失败。"""
        if wp != self.MARK:
            return False
        self.moves += 1
        self.valid &= (self.armed and self.moves == self.sent
                       and (lp & 65535, lp >> 16) == self.point(self.moves))
        return True


def run(kind):
    """编辑与勾选次数由窗口过程独立统计，不采集桌面或其他窗口的文字。"""
    reference = kind in ("reference", "COOP-02")
    motion = Motion()
    state = dict(changes=0, writes=0, misses=0, sent=0, blurred=0, inactive=0, activated=0)
    pending = Queue()
    signal = wc.WM_APP + 50

    def results():
        """反馈严格有界的测试结果，参照窗内容只作长度和一致性检查。"""
        pair = gui.SendMessage(edit, wc.EM_GETSEL, 0, 0)
        # pywin32 的 GetWindowText 在本机只返回前 511 个字符。按真实长度读取专用控件。
        length = gui.SendMessage(edit, wc.WM_GETTEXTLENGTH, 0, 0)
        if not 0 <= length <= 32767:
            raise RuntimeError("测试编辑框长度异常")
        buf = ctypes.create_unicode_buffer(length + 1)
        received = gui.SendMessage(edit, wc.WM_GETTEXT, length + 1, ctypes.addressof(buf))
        if received != length:
            raise RuntimeError("参照输入读取不完整")
        value = buf.value
        text = value if not reference and value in ("", "ABCD", "原稿", "待复核") else ""
        return dict(state, edit=edit, start=pair & 65535, end=(pair >> 16) & 65535, text=text,
                    moves=motion.moves, path_ok=motion.valid,
                    intact=value == "x" * state["sent"] if reference else value == text,
                    checked=bool(gui.SendMessage(box, wc.BM_GETCHECK, 0, 0)))

    def command(word):
        """参照字符仅发给自身编辑框，可同时向主窗留白发送定向移动。"""
        if word == "focus" and reference:
            gui.ShowWindow(hwnd, wc.SW_SHOWNORMAL)
            gui.SetForegroundWindow(hwnd)
            gui.SetFocus(edit)
        elif reference and word.startswith("grant-canvas "):
            # 当前参照窗只允许已验证的专用画布进程取得前台，不能使用通配 PID。
            target = int(word.split()[1])
            import win32process
            if gui.GetWindowText(target) != "NowTime 任务测试 CANVAS" or gui.GetForegroundWindow() != hwnd:
                raise RuntimeError("未核实抢占测试的窗口")
            pid = win32process.GetWindowThreadProcessId(target)[1]
            if not pid or not ctypes.windll.user32.AllowSetForegroundWindow(pid):
                raise RuntimeError("不能授权测试画布")
        elif word in ("type", "type-motion") and reference:
            if gui.GetForegroundWindow() != hwnd or gui.GetFocus() != edit:
                return {"lost": True}
            gui.SendMessage(edit, wc.WM_CHAR, ord("x"), 1)
            state["sent"] += 1
            if word == "type-motion":
                motion.send(hwnd)
            return {"sent": state["sent"], "blurred": state["blurred"], "inactive": state["inactive"],
                    "moves": motion.moves, "path_ok": motion.valid}
        elif word == "undo" and kind == "COOP-01":
            gui.SendMessage(box, wc.BM_SETCHECK, 0, 0)
        elif word == "placeholder" and kind == "WIN-09":
            gui.ShowWindow(placeholder, wc.SW_SHOWNA)
        elif word == "reveal" and kind == "WIN-09":
            gui.ShowWindow(placeholder, wc.SW_HIDE)
            gui.ShowWindow(box, wc.SW_SHOWNA)
        elif word == "close":
            gui.DestroyWindow(hwnd)
            return {}
        elif word != "read":
            raise ValueError("未知测试指令")
        return results()

    def proc(window, msg, wp, lp):
        """在 UI 线程运行查询，输入管道结束后自行退出。"""
        if msg == wc.WM_CLOSE:
            gui.DestroyWindow(window)
            return 0
        if msg == wc.WM_DESTROY:
            gui.PostQuitMessage(0)
            return 0
        if reference and msg == wc.WM_MOUSEMOVE and motion.receive(wp, lp):
            return 0
        if msg == signal and not pending.empty():
            try:
                result = command(pending.get_nowait())
            except Exception as exc:
                result = {"error": type(exc).__name__}
            print(json.dumps(result), flush=True)
            return 0
        if msg == wc.WM_ACTIVATE and wp & 65535 == wc.WA_INACTIVE:
            state["inactive"] += 1
            # 新前台句柄只经专用管道作内存比对，报告仅记录关系。
            state["activated"] = int(lp or 0)
        if msg == wc.WM_COMMAND:
            if wp == 101:
                state["changes"] += 1
            elif wp & 65535 == 103 and wp >> 16 == wc.EN_KILLFOCUS:
                state["blurred"] += 1
            elif wp & 65535 == 103 and wp >> 16 == wc.EN_CHANGE:
                state["writes"] += 1
        if msg == wc.WM_LBUTTONDOWN:
            state["misses"] += 1
        return gui.DefWindowProc(window, msg, wp, lp)

    klass = gui.WNDCLASS()
    klass.lpszClassName = "NowTimeTaskWindow"
    klass.lpfnWndProc = proc
    klass.hInstance = win32api.GetModuleHandle(None)
    klass.hbrBackground = wc.COLOR_WINDOW + 1
    gui.RegisterClass(klass)
    width = win32api.GetSystemMetrics(0)
    x = max(550, width - 440) if reference else 48
    hwnd = gui.CreateWindow(klass.lpszClassName, "NowTime 任务测试 " + kind, wc.WS_OVERLAPPEDWINDOW,
                            x, 70, 385, 242, 0, 0, klass.hInstance, None)

    def child(name, label, top, ident, flags=0, visible=True):
        """用标准 HWND 让真实 UIA 提供角色、名称、编辑与勾选模式。"""
        return gui.CreateWindow(name, label, wc.WS_CHILD | (wc.WS_VISIBLE if visible else 0) | flags,
                                18, top, 318, 28, hwnd, ident, klass.hInstance, None)

    label = "自动换行" if kind in ("WIN-01", "wrap") else "显示行号"
    box = child("BUTTON", label, 12, 101, wc.BS_AUTOCHECKBOX, kind not in ("WIN-09", "reference"))
    if kind == "WIN-09":
        placeholder = child("STATIC", label, 12, 104, visible=False)
    child("STATIC", "参照输入" if reference else "备注", 53, 102)
    text = {"WIN-04": "ABCD", "WIN-08": "原稿"}.get(kind, "")
    edit = child("EDIT", text, 83, 103, wc.WS_BORDER | wc.ES_AUTOHSCROLL | wc.WS_TABSTOP)
    if kind == "WIN-04":
        gui.SendMessage(edit, wc.EM_SETSEL, 2, 2)
    state["writes"] = 0
    if reference:
        def track_focus(child, msg, wp, lp):
            """只在本进程记录参照编辑框的失焦去向，不检查任何外部窗口内容。"""
            if msg == wc.WM_KILLFOCUS:
                state["focus_to"] = int(wp or 0)
            return gui.CallWindowProc(original, child, msg, wp, lp)

        original = gui.SetWindowLong(edit, wc.GWL_WNDPROC, track_focus)
    gui.ShowWindow(hwnd, wc.SW_SHOWNOACTIVATE)
    gui.UpdateWindow(hwnd)
    print(json.dumps(dict(hwnd=hwnd, pid=os.getpid())), flush=True)

    def reader():
        """只接受父进程管道的固定控制命令，不执行传入代码。"""
        for line in sys.stdin:
            pending.put(line.strip())
            gui.PostMessage(hwnd, signal, 0, 0)
            if line.strip() == "close":
                return
        gui.PostMessage(hwnd, wc.WM_CLOSE, 0, 0)

    threading.Thread(target=reader, daemon=True).start()
    gui.PumpMessages()


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "--fixture":
    run(sys.argv[2])
