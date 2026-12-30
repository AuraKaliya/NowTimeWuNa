"""本次前台控制的物理输入通知。仅报告活动类别，不保留按键内容或坐标。"""

import ctypes as c
from ctypes import wintypes as w

from PySide6.QtCore import QAbstractNativeEventFilter
from PySide6.QtWidgets import QApplication


class _Device(c.Structure):
    _fields_ = [("page", w.USHORT), ("usage", w.USHORT), ("flags", w.DWORD), ("target", w.HWND)]


class _Header(c.Structure):
    _fields_ = [("kind", w.DWORD), ("size", w.DWORD), ("device", w.HANDLE), ("parameter", w.WPARAM)]


_user = c.WinDLL("user32", use_last_error=True)
_register = _user.RegisterRawInputDevices
_register.argtypes = (c.POINTER(_Device), w.UINT, w.UINT)
_register.restype = w.BOOL
_read = _user.GetRawInputData
_read.argtypes = (w.HANDLE, w.UINT, w.LPVOID, c.POINTER(w.UINT), w.UINT)
_read.restype = w.UINT


def _activity(raw):
    """忽略非设备输入、松键与零位移。Esc 只报告按下和释放供紧急退出计数。"""
    header = _Header.from_buffer_copy(raw)
    if not header.device:
        return None
    start = c.sizeof(_Header)
    if header.kind == 1 and len(raw) >= start + 16:
        released = raw[start + 2] & 1
        if raw[start + 6:start + 8] == b"\x1b\x00":
            return "esc-up" if released else "esc-down"
        return None if released else "key"
    if header.kind == 0 and len(raw) >= start + 24:
        if int.from_bytes(raw[start + 4:start + 6], "little") & 0x7ff5:
            return "button"
        if any(raw[start + 12:start + 20]):
            return "move"
    return None


class PhysicalInput(QAbstractNativeEventFilter):
    """仅在获授权的会话内接收设备活动，不拦截或重定向系统输入。"""

    def __init__(self, callback):
        """保留当前 UI 线程的活动通知。"""
        super().__init__()
        self.callback = callback
        self.window = 0

    def start(self, hwnd):
        """绑定已存在的面板窗口，同时保留应用收到的普通键鼠消息。"""
        self.close()
        devices = (_Device * 2)(_Device(1, 2, 0x100, hwnd), _Device(1, 6, 0x100, hwnd))
        if not _register(devices, 2, c.sizeof(_Device)):
            raise OSError("无法开启人工接管检测。")
        self.window = hwnd
        QApplication.instance().installNativeEventFilter(self)

    def close(self):
        """会话结束时注销活动通知并清除当前窗口身份。"""
        if self.window:
            self.window = 0
            QApplication.instance().removeNativeEventFilter(self)
            devices = (_Device * 2)(_Device(1, 2, 1, None), _Device(1, 6, 1, None))
            _register(devices, 2, c.sizeof(_Device))

    def nativeEventFilter(self, event_type, message):
        """只读取 WM_INPUT 的短记录。任何情况下均由 Windows 正常继续分发。"""
        if self.window and bytes(event_type) == b"windows_generic_MSG":
            msg = w.MSG.from_address(int(message))
            if msg.message == 0xFF and msg.hWnd == self.window:
                buffer = c.create_string_buffer(96)
                size = w.UINT(c.sizeof(buffer))
                count = _read(msg.lParam, 0x10000003, buffer, c.byref(size), c.sizeof(_Header))
                if c.sizeof(_Header) <= count <= c.sizeof(buffer):
                    signal = _activity(buffer.raw[:count])
                    if signal:
                        self.callback(signal)
                else:
                    self.callback("unknown")
        return False, 0
