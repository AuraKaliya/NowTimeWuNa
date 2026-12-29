"""只允许受控进程的样本窗口和前台参照输入，按真实 UIA 与系统路由观测互不干扰。"""

from contextlib import ExitStack, contextmanager
import ctypes
import json
import os
from pathlib import Path
from queue import Queue, Empty
import subprocess
import sys
from threading import Thread, Event, Lock
from time import monotonic, sleep
from unittest.mock import patch

import win32api
import win32con as wc
import win32gui as gui
import win32process

from nowtime.adapters.windows import foreground, input_focus
from nowtime.core.observation import Source

ROOT = Path(__file__).resolve().parents[3]
TMP = ROOT / "build" / "tmp"
WPF = {"WIN-02", "WIN-05", "WIN-06", "WIN-07", "WIN-10", "TASK-01"}
CANVAS = {"CANVAS", "CANVAS-DUP", "CANVAS-EMPTY"}


def compile_host():
    """仅编译专用控件程序，不启动图形进程。"""
    fx = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319"
    src = Path(__file__).with_name("TaskControls.cs")
    TMP.mkdir(exist_ok=True, parents=True)
    exe = TMP / "TaskControls.exe"
    subprocess.run([str(fx / "csc.exe"), "/nologo", "/codepage:65001", "/target:exe", "/platform:x64",
                    "/optimize+", f"/out:{exe}", f"/reference:{fx}/System.Xaml.dll",
                    *[f"/reference:{fx}/WPF/{dll}.dll" for dll in
                      ("WindowsBase", "PresentationCore", "PresentationFramework", "UIAutomationTypes")],
                    str(src), str(src.with_name("CatalogPanel.cs")), str(src.with_name("AtlasPanel.cs"))],
                   cwd=ROOT, check=True, timeout=45, creationflags=subprocess.CREATE_NO_WINDOW)
    return exe


class Interrupted(RuntimeError):
    """用户操作优先，停止整批，不自动切回或重新启动。"""


def interactive_desktop():
    """无前台窗口时只允许在已解锁的同一默认桌面建立初始参照窗。"""
    user = ctypes.WinDLL("user32")
    user.OpenInputDesktop.restype = user.GetThreadDesktop.restype = ctypes.c_void_p
    desk = user.OpenInputDesktop(0, False, 1)
    if not desk:
        return False
    try:
        for handle in (desk, user.GetThreadDesktop(win32api.GetCurrentThreadId())):
            name = ctypes.create_unicode_buffer(128)
            count = ctypes.c_ulong()
            if (not user.GetUserObjectInformationW(ctypes.c_void_p(handle), 2, name, ctypes.sizeof(name),
                                                   ctypes.byref(count)) or name.value.casefold() != "default"):
                return False
        return bool(user.GetShellWindow())
    finally:
        user.CloseDesktop(ctypes.c_void_p(desk))


class Idle:
    """只记录系统输入时间戳，不监听按键内容。"""

    def __init__(self, *, preparing_reference=False):
        """在打开窗口前连续核实桌面空闲、未锁定且没有按键按住。"""
        self.preparing_reference = preparing_reference
        self.last = win32api.GetLastInputInfo()
        if ((win32api.GetTickCount() - self.last) & 0xffffffff) < 8000:
            raise Interrupted("桌面仍有输入")
        self.check()

    def check(self):
        """用户输入改变即停止，只保留已经核实的结果。"""
        if win32api.GetLastInputInfo() != self.last:
            raise Interrupted("检测到新输入")
        if not gui.GetForegroundWindow() and not (self.preparing_reference and interactive_desktop()):
            raise Interrupted("输入桌面不可用")
        if any(win32api.GetAsyncKeyState(k) & 0x8000
                                                for k in (1, 2, 4, 16, 17, 18, 27, 91, 92)):
            raise Interrupted("桌面或按键状态不稳定")


def check_session_input():
    """旧专项与子进程继承总控的输入基线，观察到改变后即使再空闲也禁止发令。"""
    stamp = os.environ.get("NOWTIME_TEST_IDLE_STAMP")
    if stamp is not None and str(Idle().last) != stamp:
        raise Interrupted("专项执行期间有用户输入")


class Host:
    """与独立进程以有限命令通信。关闭只针对当前子进程的管道。"""

    def __init__(self, case):
        self.case = case
        self.title = "NowTime 任务测试 " + case
        self.lines = Queue()
        self.lock = Lock()
        self.proc = None

    def __enter__(self):
        """验证管道交付的真实窗口身份。虚拟环境启动器可能额外创建 Python 子进程。"""
        self.wpf = self.case in WPF or self.case in ("EXPLORE", "ORDERS", "CATALOG")
        script = "canvas_window.py" if self.case in CANVAS else "task_window.py"
        args = [str(TMP / "TaskControls.exe"), self.case] if self.wpf else [
            sys.executable, "-B", "-X", "utf8", str(Path(__file__).with_name(script)),
            "--fixture", self.case]
        startup = None
        if self.case in ("EXPLORE", "ORDERS", "CATALOG") or self.case in CANVAS:
            startup = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW,
                                             wShowWindow=wc.SW_SHOWNOACTIVATE)
        self.proc = subprocess.Popen(args, cwd=ROOT, startupinfo=startup, creationflags=subprocess.CREATE_NO_WINDOW,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     text=True, encoding="utf8", stderr=subprocess.DEVNULL)

        def pump():
            """管道读取终止时解除等待，不阻塞桌面。"""
            try:
                for line in self.proc.stdout:
                    self.lines.put(line)
            finally:
                self.lines.put("")

        self.reader = Thread(target=pump, daemon=True)
        self.reader.start()
        try:
            hello = self.receive(15)
            if self.wpf:
                self.hwnd, self.pid = hello, self.proc.pid
            else:
                self.hwnd, self.pid = hello["hwnd"], hello["pid"]
            self.validate()
            return self
        except BaseException:
            self.close()
            raise

    def validate(self):
        """每次请求前核实句柄、标题、进程与子进程仍在运行。"""
        if (self.proc.poll() is not None or not gui.IsWindow(self.hwnd)
                or win32process.GetWindowThreadProcessId(self.hwnd)[1] != self.pid
                or gui.GetWindowText(self.hwnd) != self.title):
            raise RuntimeError("专用窗口已改变")

    def source(self):
        """只向产品传入本夹具的身份和明确的视觉权限。"""
        self.validate()
        return Source(self.hwnd, self.title, self.pid, self.case == "WIN-09")

    def receive(self, timeout=3):
        """拒绝超时、子进程退出和协议异常。"""
        try:
            raw = self.lines.get(timeout=timeout)
        except Empty:
            raise TimeoutError("专用窗口没有响应") from None
        if not raw:
            raise RuntimeError("专用进程已退出")
        value = json.loads(raw.lstrip("\ufeff"))
        if isinstance(value, dict) and "error" in value:
            raise RuntimeError("专用窗口执行失败")
        return value

    def send(self, verb):
        """仅通过自有管道发送命令。"""
        with self.lock:
            self.validate()
            self.proc.stdin.write(verb + "\n")
            self.proc.stdin.flush()
            return self.receive()

    def focus(self, idle):
        """只在正式计时前显示专用参照窗，不能取得前台时停止。"""
        idle.check()
        result = self.send("focus")
        self.edit = result["edit"]
        sleep(.25)
        idle.check()
        state = input_focus.current()
        if (not state.known or state.foreground != self.hwnd or state.keyboard != self.edit
                or not gui.IsChild(self.hwnd, self.edit) or state.capture):
            raise Interrupted("参照窗未持有独立焦点")

    def close(self):
        """通过自有管道结束测试子程序，越时只终止 Popen 所持对象。"""
        if not self.proc:
            return
        try:
            try:
                self.proc.stdin.close()
            except BrokenPipeError:
                pass
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=3)
        finally:
            self.reader.join(2)
            self.proc.stdout.close()
            if self.reader.is_alive():
                raise RuntimeError("专用窗口回读线程未退出")

    def __exit__(self, *_):
        self.close()


class Sentinel:
    """监测计时段，禁止产品端借用全局输入，参照字符仅发给自有前台编辑框。"""

    def __init__(self, ref, typing, idle, cancel):
        self.ref, self.typing, self.idle, self.cancel = ref, typing, idle, cancel
        self.halt = Event()
        self.targets = ()
        self.destination = set()
        self.error = None
        self.sent = self.samples = 0
        self.motion = False
        self.moves = 0
        self.times = []
        self.inactive = self.blurred = 0
        self.front = self.focus = self.lost = self.pointer = self.clip = self.global_input = False

    def guard(self):
        """检测到干扰或实际用户活动，立即向会话发送取消信号。"""
        if self.error:
            raise self.error
        self.idle.check()

    def classify(self, hwnd):
        """报告只保留窗口与专用目标的关系，不读取应用名、标题和内容。"""
        if not hwnd:
            self.destination.add("未知")
        else:
            self.destination.add("目标窗口" if hwnd in self.targets else "其他窗口")

    def observe(self):
        """只比较路由标识、指针位置和剪贴板序号，不记录真实输入或剪贴板值。"""
        route = input_focus.current()
        self.samples += 1
        seq = ctypes.windll.user32.GetClipboardSequenceNumber()
        if not route.known or not seq or not self.seq:
            raise Interrupted("无法确认输入路由或剪贴板序号")
        if route.foreground != self.ref.hwnd:
            self.classify(route.foreground)
        self.front |= route.foreground != self.ref.hwnd
        self.focus |= route.keyboard != self.ref.edit
        self.pointer |= bool(route.capture) or gui.GetCursorPos() != self.origin
        self.clip |= self.seq != seq
        if self.front or self.focus or self.pointer or self.clip:
            self.cancel()

    def check_events(self, reply):
        """用参照进程自己的事件补齐两次轮询之间失焦又恢复的情况。"""
        self.blurred = reply["blurred"] - self.before["blurred"]
        self.inactive = reply["inactive"] - self.before["inactive"]
        if self.inactive and "activated" in reply:
            self.classify(reply["activated"])
        if self.blurred or self.inactive:
            self.front |= bool(self.inactive)
            self.focus |= bool(self.blurred)
            self.cancel()
        if self.motion and self.typing:
            if not all(type(row.get(key)) is int and row[key] >= 0
                       for row in (self.before, reply) for key in ("moves", "sent")):
                raise Interrupted("参照移动消息缺少独立计数。")
            self.moves = reply["moves"] - self.before["moves"]
            if (self.before.get("path_ok") is not True or reply.get("path_ok") is not True
                    or self.moves != self.sent or self.sent != reply["sent"] - self.before["sent"]):
                raise Interrupted("参照移动轨迹、消息数量或字符数量不一致。")

    def watch(self):
        """约每十毫秒巡检路由，持续输入轮约每五十毫秒向参照窗发一个字符。"""
        at = 0
        try:
            while not self.halt.is_set():
                self.idle.check()
                self.observe()
                if self.typing and monotonic() >= at and not self.front and not self.focus:
                    reply = self.ref.send("type-motion" if self.motion else "type")
                    if reply.get("lost"):
                        self.focus = True
                        self.cancel()
                    else:
                        self.sent += 1
                        self.times.append(monotonic())
                        self.check_events(reply)
                    at = monotonic() + .05
                self.halt.wait(.01)
        except Exception as exc:
            self.error = exc
            self.cancel()

    @contextmanager
    def monitor(self):
        """参照窗的焦点与输入内容必须独立成立，结束后检查在途输入。"""
        self.guard()
        self.origin = gui.GetCursorPos()
        self.seq = ctypes.windll.user32.GetClipboardSequenceNumber()
        self.observe()
        if self.front or self.focus or self.pointer:
            raise Interrupted("未取得本轮参照输入初态")
        self.before = self.ref.send("read")
        thread = Thread(target=self.watch, daemon=True)

        def deny(*args, **kwargs):
            """任何前台回退都计入失败。"""
            self.global_input = True
            self.cancel()
            raise AssertionError("检测到全局输入尝试")

        with ExitStack() as stack:
            for obj, field in ((gui, "SetForegroundWindow"), (win32api, "SetCursorPos"),
                               (foreground, "activate"), (foreground, "_send"), (foreground, "execute")):
                stack.enter_context(patch.object(obj, field, deny))
            thread.start()
            try:
                yield
            finally:
                self.halt.set()
                thread.join(4)
                if thread.is_alive():
                    raise Interrupted("参照输入线程超时")
                self.guard()
                self.observe()
                result = self.ref.send("read")
                self.check_events(result)
                self.lost = not result["intact"] or result["sent"] - self.before["sent"] != self.sent
                if self.samples < 3 or self.typing and self.sent < 2:
                    raise Interrupted("并行输入证据不足")

    def flags(self):
        """按任务库记入实际干扰。"""
        return {"前台被抢": self.front or self.focus, "指针受扰": self.pointer,
                "按键误送": self.lost, "剪贴板受扰": self.clip}
