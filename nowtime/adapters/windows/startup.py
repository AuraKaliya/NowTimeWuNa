"""受控进程的非激活启动与前台核对。不锁定、不恢复、不切换用户焦点。"""

import ctypes as c
import subprocess
from ctypes import wintypes as w

import win32con as wc
import win32gui as gui
import win32process

from nowtime.core.observation import DesktopError, Takeover


def quiet_startup(*, hidden=False):
    """仅给能遵从首次显示方式的已知进程使用。调用方仍要实测启动期输入归属。"""
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = wc.SW_HIDE if hidden else wc.SW_SHOWNOACTIVATE
    return info


_foreground = wc.EVENT_SYSTEM_FOREGROUND
_callback = c.WINFUNCTYPE(None, w.HANDLE, w.DWORD, w.HWND, w.LONG, w.LONG, w.DWORD, w.DWORD)
_user = c.WinDLL("user32", use_last_error=True)
_listen = _user.SetWinEventHook
_listen.argtypes = (w.DWORD, w.DWORD, w.HMODULE, _callback, w.DWORD, w.DWORD, w.DWORD)
_listen.restype = w.HANDLE
_release = _user.UnhookWinEvent
_release.argtypes = (w.HANDLE,)
_release.restype = w.BOOL


class StartupWatch:
    """在创建窗口前按专用 PID 订阅激活通知。仅在同一工作线程收取和释放事件。"""

    def __init__(self, pid):
        """禁止向所有进程订阅，不保存句柄、标题、输入内容或其它应用信息。"""
        if type(pid) is not int or not 0 < pid <= 0xffffffff:
            raise DesktopError("无法核实后台进程。")
        self.pid = pid
        self.activated = False
        self._callback = _callback(self._active)

    def _active(self, *_):
        """只记录本进程是否取得过前台，包括稍后已自行退回的情况。"""
        self.activated = True

    def verify(self):
        """处理本线程已排队的激活通知，另外核对当前前台归属。"""
        if gui.PumpWaitingMessages():
            raise DesktopError("后台窗口启动已中断。")
        front = gui.GetForegroundWindow()
        if front and win32process.GetWindowThreadProcessId(front)[1] == self.pid:
            self.activated = True
        if self.activated:
            raise Takeover("新窗口启动时取得了前台，已停止后台操作。")

    def __enter__(self):
        """在应用开窗之前验证进程没有已经处于前台的窗口。"""
        self._handle = _listen(_foreground, _foreground, None, self._callback, self.pid, 0,
                               wc.WINEVENT_OUTOFCONTEXT)
        if not self._handle:
            raise DesktopError("无法监测启动时的焦点，未继续开窗。")
        try:
            self.verify()
        except BaseException:
            _release(self._handle)
            raise
        return self

    def __exit__(self, kind, value, traceback):
        """启动失败、取消和正常完成都在监测线程退订。"""
        try:
            if kind is None:
                self.verify()
        finally:
            _release(self._handle)
