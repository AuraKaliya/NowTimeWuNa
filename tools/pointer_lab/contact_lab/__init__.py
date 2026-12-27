"""限项目自建 Qt 6.12.1 离屏应用的完整触点测试帧。只允许窗口逻辑坐标和两个固定编号。"""

import ctypes
import os
from pathlib import Path
import sys

from PySide6 import QtCore
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickWindow
from shiboken6 import getCppPointer, isValid

from ..bindable import _digest, _runtime


_FOLDER = Path(__file__).resolve().parent
_BUILD = _FOLDER.parents[2] / "build" / "pointer-lab-contact"
_SDK = (
    "6b8c81b918263cb347a7860116e2159d3328d52ed9e58659ea76e20e574c7295",
    "70be0e0c41e9a39ab07f00462896cb5a7a69a1a1b40417b12baaf0aba86574c1",
    "0acef9905ea3724d815ed43fac2a3f87413779e9430a7fef64a4e0e996d96966",
    "4f47c97bf2b3abee7b1db630cccf9eed7993d0614480bb79b88f0e34e7ef229f",
)
_PHASE = ("down", "move", "still", "up")
_REQUIRED = dict(QT_QPA_PLATFORM="offscreen", QSG_RHI_BACKEND="software", QT_QUICK_BACKEND="software",
                 QML_DISABLE_DISK_CACHE="1", QML_NO_TOUCH_COMPRESSION="1")


def load():
    """在专用应用创建任何窗口前加载一次。与位置核验共用同一套运行时摘要检查。"""
    app = QGuiApplication.instance()
    if (sys.platform != "win32" or ctypes.sizeof(ctypes.c_void_p) != 8 or QtCore.qVersion() != "6.12.1"
            or not isinstance(app, QGuiApplication) or app.thread() != QtCore.QThread.currentThread()
            or app.platformName() != "offscreen" or app.allWindows()
            or any(os.environ.get(k) != v for k, v in _REQUIRED.items())):
        raise RuntimeError("需要无窗口的专用离屏进程并禁用触点合并")
    _runtime()
    binary = _BUILD / "contact_frames.dll"
    try:
        recorded = (_BUILD / "validated.txt").read_text("ascii").split()
        expected = [*map(_digest, (binary, _FOLDER / "contacts.cpp", _FOLDER / "Build.ps1")), *_SDK]
    except OSError as exc:
        raise RuntimeError("请先构建独立的 Qt 触点实验组件") from exc
    if recorded != expected:
        raise RuntimeError("需用匹配的 SDK 和源码重新构建触点测试组件")
    lib = ctypes.PyDLL(str(binary))
    lib.lab_open_touch.argtypes, lib.lab_open_touch.restype = (), ctypes.c_int
    lib.lab_touch_frame.argtypes = (ctypes.c_size_t,) + (ctypes.c_int,)*9
    lib.lab_touch_frame.restype = ctypes.c_int
    if not lib.lab_open_touch():
        raise RuntimeError("当前离屏进程不能登记测试设备")

    def send(window, samples):
        """一帧含所有仍按住或本帧松开的触点。Qt 返回值只说明本次请求，不能据此重发。"""
        if (not isValid(app) or app.thread() != QtCore.QThread.currentThread()
                or not isinstance(window, QQuickWindow) or not isValid(window)
                or app.focusWindow() is not window or not window.isVisible() or app.allWindows() != [window]):
            raise RuntimeError("需要唯一聚焦的自有离屏窗口")
        if type(samples) not in (list, tuple) or len(samples) not in (1, 2):
            raise ValueError("仅接收一或两个触点")
        fields = []
        for sample in samples:
            if type(sample) not in (tuple, list) or len(sample) != 4:
                raise ValueError("每个触点需要编号、阶段和两个坐标")
            uid, phase, x, y = sample
            if (type(uid) is not int or uid not in (1, 2) or type(phase) is not str or phase not in _PHASE
                    or type(x) is not int or type(y) is not int or not 0 <= x < window.width()
                    or not 0 <= y < window.height()):
                raise ValueError("触点编号、阶段、坐标类型或边界错误")
            fields.extend((uid, _PHASE.index(phase), x, y))
        if len(fields) == 4:
            fields.extend((0, 0, 0, 0))
        result = lib.lab_touch_frame(getCppPointer(window)[0], len(samples), *fields)
        if result < 0:
            raise ValueError("触点阶段、静止位置、窗口归属或完整性无法确认")
        return bool(result)

    return send
